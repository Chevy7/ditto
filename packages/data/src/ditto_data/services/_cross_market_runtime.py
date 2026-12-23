"""Shared cross-market client pool, Wave 4, and bootstrap helpers for Data Lake v2."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Protocol

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.crypto import fetch_crypto_bar_daily_range
from ditto_data.ingestion.fetchers.futures import (
    fetch_fut_cn_bar_daily_range,
    fetch_fut_global_bar_daily_range,
)
from ditto_data.ingestion.fetchers.indices_futures import (
    derive_index_futures_basis_from_cn_bars,
    fetch_index_daily_range,
    fetch_index_global_range,
)
from ditto_data.ingestion.fetchers.macro_fx import (
    CrossMarketFetchOptions,
    fetch_commodity_spot_bar_daily_range,
    fetch_fx_bar_daily_range,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.binance import BinanceVisionClient
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.twelvedata import TwelveDataClient
from ditto_data.sources.yahoo import YahooChartClient

__all__ = [
    "CROSS_MARKET_WAVE_LOOKBACK_DAYS",
    "SharedCrossMarketClients",
    "build_cross_market_bootstrap_dispatch",
    "build_cross_market_tushare_wave_handlers",
    "build_crypto_wave_handler",
    "build_fut_global_wave_handler",
    "load_bootstrap_cn_futures",
    "load_persisted_cn_futures_range",
    "load_prior_cn_futures_dominant_contracts",
]

# Keep Wave 4 cross-market re-reads inside LakePartitionWriter's 3-trading-day
# unsealed window so TwelveData <-> Tushare <-> Yahoo failover never trips the
# historical tamper breaker, while capping end_date at target_date - 1d so
# unclosed intraday bars at 08:45 CST are never ingested prematurely.
CROSS_MARKET_WAVE_LOOKBACK_DAYS: Final[int] = 3


class SharedCrossMarketClients:
    """
    Thread-safe lazy pool sharing external cross-market HTTP clients per run.

    Preserves TwelveData's 700/day quota latch & 6/min rate throttle, Yahoo's
    3-state circuit breaker, and Binance Vision's HTTP connection pool across
    parallel Wave 4 threads and multi-year bootstrap loops.
    """

    def __init__(
        self,
        *,
        twelvedata_api_key: str = "",
        binance_factory: Callable[[], BinanceVisionClient] = BinanceVisionClient,
        yahoo_factory: Callable[[], YahooChartClient] = YahooChartClient,
        twelvedata_factory: Callable[..., TwelveDataClient] = TwelveDataClient,
    ) -> None:
        self._lock = threading.Lock()
        self._twelvedata_api_key = twelvedata_api_key
        self._binance_factory = binance_factory
        self._yahoo_factory = yahoo_factory
        self._twelvedata_factory = twelvedata_factory
        self._binance: BinanceVisionClient | None = None
        self._yahoo: YahooChartClient | None = None
        self._twelvedata: TwelveDataClient | None = None

    def binance(self) -> BinanceVisionClient:
        with self._lock:
            if self._binance is None:
                self._binance = self._binance_factory()
            return self._binance

    def yahoo(self) -> YahooChartClient:
        with self._lock:
            if self._yahoo is None:
                self._yahoo = self._yahoo_factory()
            return self._yahoo

    def twelvedata(self) -> TwelveDataClient:
        with self._lock:
            if self._twelvedata is None:
                self._twelvedata = self._twelvedata_factory(
                    api_key=self._twelvedata_api_key
                )
            return self._twelvedata

    def close(self) -> None:
        with self._lock:
            clients = (self._binance, self._yahoo, self._twelvedata)
            self._binance = None
            self._yahoo = None
            self._twelvedata = None
        for client in clients:
            if client is not None and hasattr(client, "close"):
                client.close()


def load_prior_cn_futures_dominant_contracts(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> dict[int, str]:
    """Read latest persisted ``dominant_contract`` per instrument before cutoff."""
    if lake_reader is None:
        return {}
    parts = [
        p
        for p in (str(before_date.year), str(before_date.year - 1))
        if p in lake_reader.list_partitions("fut_cn_bar_daily")
    ]
    if not parts:
        return {}
    try:
        df = (
            lake_reader.scan_dataset(
                "fut_cn_bar_daily",
                partition_keys=parts,
                columns=["instrument_id", "trade_date", "dominant_contract"],
            )
            .filter(pl.col("trade_date") < before_date)
            .sort(["instrument_id", "trade_date"])
            .group_by("instrument_id")
            .agg(
                pl.col("dominant_contract")
                .drop_nulls()
                .last()
                .alias("dominant_contract")
            )
            .collect()
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return {}
    return {
        int(row["instrument_id"]): str(row["dominant_contract"]).strip().upper()
        for row in df.iter_rows(named=True)
        if row.get("instrument_id") is not None and row.get("dominant_contract")
    }


def load_persisted_cn_futures_range(
    lake_reader: LakePartitionReader | None,
    *,
    start_date: date,
    end_date: date,
) -> pl.DataFrame | None:
    """Read persisted ``fut_cn_bar_daily`` rows covering ``[start_date, end_date]``."""
    if lake_reader is None:
        return None
    available = set(lake_reader.list_partitions("fut_cn_bar_daily"))
    years = [
        str(y) for y in range(start_date.year, end_date.year + 1) if str(y) in available
    ]
    if not years:
        return None
    try:
        frame = (
            lake_reader.scan_dataset("fut_cn_bar_daily", partition_keys=years)
            .filter(
                (pl.col("trade_date") >= start_date)
                & (pl.col("trade_date") <= end_date)
            )
            .collect()
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return None
    return frame if not frame.is_empty() else None


def load_bootstrap_cn_futures(
    *,
    fut_cn_by_year: Mapping[int, pl.DataFrame] | None,
    expected_years: Sequence[int],
    lake_reader: LakePartitionReader | None,
    date_range: tuple[date, date],
) -> pl.DataFrame | None:
    """Combine in-memory bootstrap years with persisted disk years for resume safety."""
    full_start, full_end = date_range
    frames: list[pl.DataFrame] = []
    covered_years: set[int] = set()
    if fut_cn_by_year:
        for year, frame in fut_cn_by_year.items():
            covered_years.add(year)
            if not frame.is_empty():
                frames.append(frame)

    missing_years = [y for y in expected_years if y not in covered_years]
    if missing_years and lake_reader is not None:
        available = set(lake_reader.list_partitions("fut_cn_bar_daily"))
        disk_years = [str(y) for y in missing_years if str(y) in available]
        if disk_years:
            try:
                disk_df = (
                    lake_reader.scan_dataset(
                        "fut_cn_bar_daily", partition_keys=disk_years
                    )
                    .filter(
                        (pl.col("trade_date") >= full_start)
                        & (pl.col("trade_date") <= full_end)
                    )
                    .collect()
                )
                if not disk_df.is_empty():
                    frames.append(disk_df)
            except (OSError, ValueError, pl.exceptions.PolarsError):
                pass
    if not frames:
        return None
    if len(frames) == 1:
        return frames[0]
    return pl.concat(frames, how="diagonal_relaxed").unique(
        subset=["instrument_id", "trade_date"], keep="last"
    )


def _cross_wave_window(target_date: date) -> tuple[date, date]:
    end_d = target_date - timedelta(days=1)
    start_d = end_d - timedelta(days=CROSS_MARKET_WAVE_LOOKBACK_DAYS - 1)
    return start_d, end_d


def build_crypto_wave_handler[TBatch](
    *,
    reference_store: ReferenceReaderPort,
    clients: SharedCrossMarketClients,
    make_batch: Callable[..., TBatch],
) -> Callable[[date], TBatch]:
    def _fetch_crypto_day(target_date: date) -> TBatch:
        start_d, end_d = _cross_wave_window(target_date)
        frame = fetch_crypto_bar_daily_range(
            start_date=start_d,
            end_date=end_d,
            reference_store=reference_store,
            client=clients.binance(),
        )
        return make_batch(
            frame=frame,
            partition_key=str(end_d.year),
            source="binance_vision",
            optional_skip=frame.is_empty(),
        )

    return _fetch_crypto_day


def build_fut_global_wave_handler[TBatch](
    *,
    reference_store: ReferenceReaderPort,
    clients: SharedCrossMarketClients,
    make_batch: Callable[..., TBatch],
) -> Callable[[date], TBatch]:
    def _fetch_fut_global_day(target_date: date) -> TBatch:
        start_d, end_d = _cross_wave_window(target_date)
        frame = fetch_fut_global_bar_daily_range(
            start_date=start_d,
            end_date=end_d,
            reference_store=reference_store,
            yahoo_client=clients.yahoo(),
        )
        return make_batch(
            frame=frame,
            partition_key=str(end_d.year),
            source="yahoo_chart",
            optional_skip=frame.is_empty(),
        )

    return _fetch_fut_global_day


class _WaveBatchLike(Protocol):
    @property
    def frame(self) -> pl.DataFrame: ...

    @property
    def source(self) -> str: ...


@dataclass(frozen=True, slots=True)
class CrossMarketWaveDeps[TBatch: _WaveBatchLike]:
    """Callbacks injected from ``lake_runtime`` into cross-market wave builders."""

    reference_store: ReferenceReaderPort
    catalog_store: LakeCatalogStore
    ts_settings: DataSourceSettings
    lake_reader: LakePartitionReader | None
    clients: SharedCrossMarketClients
    run_tushare_batch: Callable[..., TBatch]
    update_batch: Callable[[TBatch, str, bool], TBatch]
    load_prior_basis_contracts: Callable[[date], dict[str, str]]
    fallback_fetch_basis: Callable[..., pl.DataFrame]


def _run_cross_tushare_wave[TBatch: _WaveBatchLike](
    deps: CrossMarketWaveDeps[TBatch],
    *,
    dataset_key: str,
    target_date: date,
    default_source: str,
    fn: Callable[[TushareClient, list[str], date, date], pl.DataFrame],
) -> TBatch:
    start_d, end_d = _cross_wave_window(target_date)
    provenance: list[str] = []
    batch = deps.run_tushare_batch(
        ts_settings=deps.ts_settings,
        dataset_key=dataset_key,
        fn=lambda c: fn(c, provenance, start_d, end_d),
        partition_key=str(end_d.year),
        source=default_source,
        catalog_store=deps.catalog_store,
        trade_date=target_date,
    )
    source_label = "+".join(provenance) if provenance else batch.source
    return deps.update_batch(batch, source_label, batch.frame.is_empty())


def build_cross_market_tushare_wave_handlers[TBatch: _WaveBatchLike](
    deps: CrossMarketWaveDeps[TBatch],
) -> dict[str, Callable[[date], TBatch]]:
    def _fut_cn_batch(target_date: date) -> TBatch:
        prior_cn_dom = load_prior_cn_futures_dominant_contracts(
            deps.lake_reader, before_date=target_date
        )
        return deps.run_tushare_batch(
            ts_settings=deps.ts_settings,
            dataset_key="fut_cn_bar_daily",
            fn=lambda c: fetch_fut_cn_bar_daily_range(
                client=c,
                start_date=target_date,
                end_date=target_date,
                reference_store=deps.reference_store,
                prior_dominant_contracts=prior_cn_dom,
            ),
            partition_key=str(target_date.year),
            source="tushare",
            catalog_store=deps.catalog_store,
        )

    def _basis_batch(target_date: date) -> TBatch:
        prior_dom = deps.load_prior_basis_contracts(target_date)
        persisted_fut_cn = load_persisted_cn_futures_range(
            deps.lake_reader, start_date=target_date, end_date=target_date
        )

        def _fetch(client: TushareClient) -> pl.DataFrame:
            spot = fetch_index_daily_range(
                client=client,
                start_date=target_date,
                end_date=target_date,
                reference_store=deps.reference_store,
            )
            if persisted_fut_cn is not None and not persisted_fut_cn.is_empty():
                derived = derive_index_futures_basis_from_cn_bars(
                    settings=deps.ts_settings,
                    client=client,
                    fut_cn_bars=persisted_fut_cn,
                    spot_index_daily=spot,
                    reference_store=deps.reference_store,
                    prior_dominant_contracts=prior_dom,
                )
                if not derived.is_empty():
                    return derived
            return deps.fallback_fetch_basis(
                settings=deps.ts_settings,
                client=client,
                start_date=target_date,
                end_date=target_date,
                spot_index_daily=spot,
                reference_store=deps.reference_store,
                prior_dominant_contracts=prior_dom,
            )

        return deps.run_tushare_batch(
            ts_settings=deps.ts_settings,
            dataset_key="fut_index_basis_daily",
            fn=_fetch,
            partition_key="all",
            source="tushare",
            catalog_store=deps.catalog_store,
        )

    return {
        "fut_cn_bar_daily": _fut_cn_batch,
        "fut_index_basis_daily": _basis_batch,
        "idx_global_bar_daily": lambda d: _run_cross_tushare_wave(
            deps,
            dataset_key="idx_global_bar_daily",
            target_date=d,
            default_source="tushare",
            fn=lambda c, p, s, e: fetch_index_global_range(
                client=c,
                start_date=s,
                end_date=e,
                reference_store=deps.reference_store,
                yahoo_client=deps.clients.yahoo(),
                provenance_out=p,
            ),
        ),
        "fx_bar_daily": lambda d: _run_cross_tushare_wave(
            deps,
            dataset_key="fx_bar_daily",
            target_date=d,
            default_source="tushare_fxcm",
            fn=lambda c, p, s, e: fetch_fx_bar_daily_range(
                client=c,
                reference_store=deps.reference_store,
                start_date=s,
                end_date=e,
                options=CrossMarketFetchOptions(
                    twelvedata_client=deps.clients.twelvedata(),
                    yahoo_client=deps.clients.yahoo(),
                    provenance_out=p,
                ),
            ),
        ),
        "commodity_spot_bar_daily": lambda d: _run_cross_tushare_wave(
            deps,
            dataset_key="commodity_spot_bar_daily",
            target_date=d,
            default_source="tushare_fxcm",
            fn=lambda c, p, s, e: fetch_commodity_spot_bar_daily_range(
                client=c,
                reference_store=deps.reference_store,
                start_date=s,
                end_date=e,
                options=CrossMarketFetchOptions(
                    twelvedata_client=deps.clients.twelvedata(),
                    include_sge=True,
                    provenance_out=p,
                ),
            ),
        ),
    }


def _year_bounds(full_range: tuple[date, date], year: int) -> tuple[date, date]:
    return max(full_range[0], date(year, 1, 1)), min(full_range[1], date(year, 12, 31))


def _clamped_range(
    dataset_key: str, start: date, end: date
) -> tuple[date, date] | None:
    avail = LAKE_DATASET_SPECS[dataset_key].available_from
    eff_start = max(start, avail) if avail is not None else start
    return None if eff_start > end else (eff_start, end)


@dataclass(frozen=True, slots=True)
class CrossMarketBootstrapDeps:
    """Dependencies injected from ``lake_runtime`` for cross-market bootstrap."""

    reference_store: ReferenceStore
    full_range: tuple[date, date]
    clients: SharedCrossMarketClients
    resolve_reader: Callable[[], LakePartitionReader | None]
    run_tushare: Callable[[Callable[[TushareClient], pl.DataFrame], str], pl.DataFrame]
    acc_fut_cn_by_year: dict[int, pl.DataFrame]


class _YearlySliceCache:
    """Fetch a multi-year cross-market dataset once and slice yearly partitions."""

    def __init__(self, full_range: tuple[date, date]) -> None:
        self._full_range = full_range
        self._lock = threading.Lock()
        self._frames: dict[str, pl.DataFrame] = {}

    def get_year(
        self,
        dataset_key: str,
        year: int,
        fetch_all: Callable[[], pl.DataFrame],
    ) -> pl.DataFrame:
        y_start, y_end = _year_bounds(self._full_range, year)
        if _clamped_range(dataset_key, y_start, y_end) is None:
            return empty_lake_frame(dataset_key)
        with self._lock:
            cached = self._frames.get(dataset_key)
        if cached is None:
            fetched = fetch_all()
            with self._lock:
                self._frames[dataset_key] = fetched
                cached = fetched
        if cached.is_empty():
            return empty_lake_frame(dataset_key)
        sliced = cached.filter(pl.col("trade_date").dt.year() == year)
        return sliced if not sliced.is_empty() else empty_lake_frame(dataset_key)


def _load_full_fut_cn(deps: CrossMarketBootstrapDeps) -> pl.DataFrame:
    bounds = _clamped_range("fut_cn_bar_daily", *deps.full_range)
    if bounds is None:
        return empty_lake_frame("fut_cn_bar_daily")
    prior_cn_dom = load_prior_cn_futures_dominant_contracts(
        deps.resolve_reader(), before_date=bounds[0]
    )
    return deps.run_tushare(
        lambda c: fetch_fut_cn_bar_daily_range(
            client=c,
            start_date=bounds[0],
            end_date=bounds[1],
            reference_store=deps.reference_store,
            prior_dominant_contracts=prior_cn_dom,
        ),
        "fut_cn_bar_daily",
    )


def _load_full_crypto(deps: CrossMarketBootstrapDeps) -> pl.DataFrame:
    bounds = _clamped_range("crypto_bar_daily", *deps.full_range)
    if bounds is None:
        return empty_lake_frame("crypto_bar_daily")
    return fetch_crypto_bar_daily_range(
        start_date=bounds[0],
        end_date=bounds[1],
        reference_store=deps.reference_store,
        client=deps.clients.binance(),
    )


def build_cross_market_bootstrap_dispatch(
    deps: CrossMarketBootstrapDeps,
) -> dict[str, Callable[[int], pl.DataFrame]]:
    cache = _YearlySliceCache(deps.full_range)

    def _fetch_fut_cn_year(year: int) -> pl.DataFrame:
        frame = cache.get_year(
            "fut_cn_bar_daily", year, lambda: _load_full_fut_cn(deps)
        )
        if not frame.is_empty():
            deps.acc_fut_cn_by_year[year] = frame
        return frame

    return {
        "fut_cn_bar_daily": _fetch_fut_cn_year,
        "fut_global_bar_daily": lambda y: cache.get_year(
            "fut_global_bar_daily",
            y,
            lambda: fetch_fut_global_bar_daily_range(
                start_date=deps.full_range[0],
                end_date=deps.full_range[1],
                reference_store=deps.reference_store,
                yahoo_client=deps.clients.yahoo(),
            ),
        ),
        "crypto_bar_daily": lambda y: cache.get_year(
            "crypto_bar_daily", y, lambda: _load_full_crypto(deps)
        ),
        "idx_global_bar_daily": lambda y: cache.get_year(
            "idx_global_bar_daily",
            y,
            lambda: deps.run_tushare(
                lambda c: fetch_index_global_range(
                    client=c,
                    start_date=deps.full_range[0],
                    end_date=deps.full_range[1],
                    reference_store=deps.reference_store,
                    yahoo_client=deps.clients.yahoo(),
                ),
                "idx_global_bar_daily",
            ),
        ),
        "fx_bar_daily": lambda y: cache.get_year(
            "fx_bar_daily",
            y,
            lambda: deps.run_tushare(
                lambda c: fetch_fx_bar_daily_range(
                    client=c,
                    reference_store=deps.reference_store,
                    start_date=deps.full_range[0],
                    end_date=deps.full_range[1],
                    options=CrossMarketFetchOptions(
                        twelvedata_client=deps.clients.twelvedata(),
                        yahoo_client=deps.clients.yahoo(),
                    ),
                ),
                "fx_bar_daily",
            ),
        ),
        "commodity_spot_bar_daily": lambda y: cache.get_year(
            "commodity_spot_bar_daily",
            y,
            lambda: deps.run_tushare(
                lambda c: fetch_commodity_spot_bar_daily_range(
                    client=c,
                    reference_store=deps.reference_store,
                    start_date=deps.full_range[0],
                    end_date=deps.full_range[1],
                    options=CrossMarketFetchOptions(
                        twelvedata_client=deps.clients.twelvedata(),
                        include_sge=True,
                    ),
                ),
                "commodity_spot_bar_daily",
            ),
        ),
    }
