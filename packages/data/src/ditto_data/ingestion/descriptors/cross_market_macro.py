"""Declarative descriptors for rates, macro, futures, FX, commodity & crypto (11)."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.macro_indicators import FRED_INDICATORS
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import EmptyLakeBondCurveUnavailableError
from ditto_data.ingestion.descriptors.etf_cb_index import (
    finalize_non_trading_index_batch,
)
from ditto_data.ingestion.descriptors.types import (
    CROSS_MARKET_WAVE_LOOKBACK_DAYS,
    BootstrapRuntimeContext,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    clamped_dataset_range,
    make_descriptor,
)
from ditto_data.ingestion.fetchers.cn_macro import (
    fetch_cn_macro_series_range,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.ingestion.fetchers.crypto import fetch_crypto_bar_daily_range
from ditto_data.ingestion.fetchers.futures import (
    fetch_fut_cn_bar_daily_range,
    fetch_fut_global_bar_daily_range,
)
from ditto_data.ingestion.fetchers.indices_futures import (
    derive_index_futures_basis_from_cn_bars,
    fetch_index_daily_range,
    fetch_index_futures_basis_range,
    fetch_index_global_range,
)
from ditto_data.ingestion.fetchers.macro_fx import (
    CrossMarketFetchOptions,
    fetch_commodity_spot_bar_daily_range,
    fetch_fx_bar_daily_range,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.protocols import (
    BinanceKlinesClientPort,
    CnBondYieldProviderPort,
    FredMacroSyncPort,
    TwelveDataClientPort,
    YahooChartClientPort,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CROSS_MARKET_MACRO_DESCRIPTORS",
    "ingest_cn_rate_day",
    "load_bootstrap_cn_futures",
    "load_persisted_cn_futures_range",
    "load_prior_cn_futures_dominant_contracts",
]

_CN_MACRO_WAVE_LOOKBACK_DAYS: Final[int] = 95


def _cross_wave_window(target_date: date) -> tuple[date, date]:
    end_d = target_date - timedelta(days=1)
    start_d = end_d - timedelta(days=CROSS_MARKET_WAVE_LOOKBACK_DAYS - 1)
    return start_d, end_d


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


def _load_prior_dominant_contracts(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> dict[str, str]:
    if lake_reader is None or "all" not in set(
        lake_reader.list_partitions("fut_index_basis_daily")
    ):
        return {}
    existing = lake_reader.read_partition("fut_index_basis_daily", "all")
    if existing.is_empty() or not {"trade_date", "dominant_contract"}.issubset(
        existing.columns
    ):
        return {}
    key_col = (
        "product"
        if "product" in existing.columns
        else ("instrument_id" if "instrument_id" in existing.columns else None)
    )
    if key_col is None:
        return {}
    prior = (
        existing.filter(
            pl.col("trade_date").is_not_null()
            & (pl.col("trade_date") < before_date)
            & pl.col("dominant_contract").is_not_null()
        )
        .sort([key_col, "trade_date"])
        .group_by(key_col)
        .agg(pl.col("dominant_contract").last().alias("dominant_contract"))
    )
    if key_col == "product":
        return {
            str(row["product"]): str(row["dominant_contract"])
            for row in prior.iter_rows(named=True)
            if row["product"] and row["dominant_contract"]
        }
    if reference_store is None:
        return {}
    ids = [int(i) for i in prior.get_column("instrument_id").drop_nulls().to_list()]
    id_to_prod = reference_store.get_ts_codes_by_ids(ids)
    out: dict[str, str] = {}
    for row in prior.iter_rows(named=True):
        iid = row["instrument_id"]
        dom = row["dominant_contract"]
        if iid is not None and dom and (prod := id_to_prod.get(int(iid))):
            out[prod] = str(dom)
    return out


def _call_fetch_index_futures_basis(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
    spot_index_daily: pl.DataFrame,
    reference_store: ReferenceReaderPort | None = None,
    prior_dominant_contracts: Mapping[str, str] | None = None,
) -> pl.DataFrame:
    params = inspect.signature(fetch_index_futures_basis_range).parameters
    has_store = reference_store is not None and "reference_store" in params
    has_prior = bool(prior_dominant_contracts) and "prior_dominant_contracts" in params
    if has_store and has_prior:
        return fetch_index_futures_basis_range(
            settings=settings,
            client=client,
            start_date=start_date,
            end_date=end_date,
            spot_index_daily=spot_index_daily,
            reference_store=reference_store,
            prior_dominant_contracts=prior_dominant_contracts,
        )
    if has_store:
        return fetch_index_futures_basis_range(
            settings=settings,
            client=client,
            start_date=start_date,
            end_date=end_date,
            spot_index_daily=spot_index_daily,
            reference_store=reference_store,
        )
    if has_prior:
        return fetch_index_futures_basis_range(
            settings=settings,
            client=client,
            start_date=start_date,
            end_date=end_date,
            spot_index_daily=spot_index_daily,
            prior_dominant_contracts=prior_dominant_contracts,
        )
    return fetch_index_futures_basis_range(
        settings=settings,
        client=client,
        start_date=start_date,
        end_date=end_date,
        spot_index_daily=spot_index_daily,
    )


def _load_cn_bond_prior_frame(
    lake_reader: LakePartitionReader | None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame | None:
    if lake_reader is None or "all" not in lake_reader.list_partitions(
        "rate_cn_yield_daily"
    ):
        return None
    loaded = lake_reader.read_partition("rate_cn_yield_daily", "all")
    if (
        loaded.is_empty()
        or reference_store is None
        or "instrument_id" not in loaded.columns
    ):
        return None
    ids = [
        int(i)
        for i in loaded.get_column("instrument_id").drop_nulls().unique().to_list()
    ]
    id_to_vc = reference_store.get_ts_codes_by_ids(ids)
    vc_to_code = {
        "CN1Y": "CN_BOND_YIELD_1Y",
        "CN2Y": "CN_BOND_YIELD_2Y",
        "CN5Y": "CN_BOND_YIELD_5Y",
        "CN10Y": "CN_BOND_YIELD_10Y",
        "CN30Y": "CN_BOND_YIELD_30Y",
    }
    map_df = pl.DataFrame(
        {
            "instrument_id": list(id_to_vc.keys()),
            "indicator_code": [
                vc_to_code.get(v.upper(), v.upper()) for v in id_to_vc.values()
            ],
        },
        schema={"instrument_id": pl.Int64, "indicator_code": pl.String},
    )
    return loaded.join(map_df, on="instrument_id", how="inner").select(
        "indicator_code",
        pl.col("trade_date").alias("obs_date"),
        pl.col("yield_rate").alias("value"),
    )


def _count_consecutive_bond_carry_days(
    prior_frame: pl.DataFrame | None,
    *,
    before_date: date,
) -> int:
    if prior_frame is None or prior_frame.is_empty():
        return 0
    if not {"indicator_code", "obs_date"}.issubset(prior_frame.columns):
        return 0
    ten_y = (
        prior_frame.filter(
            (pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
            & (pl.col("obs_date").cast(pl.Date) < before_date)
        )
        .sort("obs_date", descending=True)
        .unique(subset=["obs_date"], keep="first", maintain_order=True)
    )
    if ten_y.is_empty():
        return 0
    count = 0
    has_flag = "is_carried_forward" in ten_y.columns
    has_source = "source" in ten_y.columns
    if has_flag or has_source:
        for row in ten_y.iter_rows(named=True):
            carried = (has_flag and bool(row.get("is_carried_forward"))) or (
                has_source and str(row.get("source") or "").endswith("_carry_forward")
            )
            if carried:
                count += 1
            else:
                break
        return count
    if "value" not in ten_y.columns:
        return 0
    values = [v for v in ten_y.get_column("value").to_list() if v is not None]
    for idx in range(len(values) - 1):
        if float(values[idx]) == float(values[idx + 1]):
            count += 1
        else:
            break
    return count


def ingest_cn_rate_day(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    allow_empty_lake_skip: bool = True,
) -> WaveFetchBatch:
    """Ingest China sovereign bond yields with 5-session carry-forward guard."""
    provider = ctx.try_source("cn_bond", CnBondYieldProviderPort)
    if provider is None:
        return WaveFetchBatch(
            frame=empty_lake_frame("rate_cn_yield_daily"),
            partition_key="all",
            source="chinabond",
            degraded_reason="cn_bond_provider_unregistered",
            optional_skip=True,
        )
    effective_target = ctx.prev_or_same_open_date(target_date)
    prior_frame = _load_cn_bond_prior_frame(ctx.lake_reader, ctx.reference_store)
    consecutive_carry_days = _count_consecutive_bond_carry_days(
        prior_frame, before_date=effective_target
    )
    fetch_params = inspect.signature(provider.fetch).parameters
    has_carry_param = "carry_forward_days_used" in fetch_params
    try:
        if prior_frame is not None and has_carry_param:
            result = provider.fetch(
                start_date=effective_target,
                end_date=effective_target,
                prior_frame=prior_frame,
                carry_forward_days_used=consecutive_carry_days,
            )
        elif prior_frame is not None:
            result = provider.fetch(
                start_date=effective_target,
                end_date=effective_target,
                prior_frame=prior_frame,
            )
        elif has_carry_param:
            result = provider.fetch(
                start_date=effective_target,
                end_date=effective_target,
                carry_forward_days_used=consecutive_carry_days,
            )
        else:
            result = provider.fetch(
                start_date=effective_target,
                end_date=effective_target,
            )
    except EmptyLakeBondCurveUnavailableError as exc:
        if allow_empty_lake_skip and prior_frame is None:
            logger.debug(
                "CN bond curve unavailable on empty lake; optional_skip",
                event="cn_bond_curve_empty_lake_skip",
                dataset_key="rate_cn_yield_daily",
                target_date=str(effective_target),
                error=failure_detail(exc),
            )
            return WaveFetchBatch(
                frame=empty_lake_frame("rate_cn_yield_daily"),
                partition_key="all",
                source="chinabond",
                degraded_reason="rate_cn_yield_daily_empty_lake_curve_not_published",
                optional_skip=True,
            )
        raise
    shaped = shape_cn_bond_yield_to_rate_daily(
        result.frame, reference_store=ctx.reference_store
    )
    return WaveFetchBatch(
        frame=shaped,
        partition_key="all",
        source=result.provider_used,
        degraded_reason=result.degraded_reason,
    )


def _ingest_cn_macro_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    if not ctx.has_tushare:
        return WaveFetchBatch(
            frame=empty_lake_frame("macro_cn_indicator_vintages"),
            partition_key="all",
            source="tushare",
            degraded_reason="tushare_token_unconfigured",
            optional_skip=True,
        )
    effective_target = ctx.prev_or_same_open_date(target_date)
    ts_settings = ctx.require_tushare_settings()
    with ctx.borrow_tushare_client(ts_settings) as client:
        frame = fetch_cn_macro_series_range(
            client=client,
            start_date=effective_target - timedelta(days=_CN_MACRO_WAVE_LOOKBACK_DAYS),
            end_date=effective_target,
            catalog_store=ctx.catalog_store,
            reference_store=ctx.reference_store,
        )
    return WaveFetchBatch(frame=frame, partition_key="all", source="tushare")


def _sync_fred_wave_pair(
    ctx: IngestionRuntimeContext, target_date: date
) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    if target_date in ctx.fred_wave_cache:
        return ctx.fred_wave_cache[target_date]
    adapter = ctx.try_source("fred", FredMacroSyncPort)
    if adapter is None:
        return None
    existing: pl.DataFrame | None = None
    if ctx.lake_reader is not None and "all" in ctx.lake_reader.list_partitions(
        "macro_us_indicator_vintages"
    ):
        loaded = ctx.lake_reader.read_partition("macro_us_indicator_vintages", "all")
        if not loaded.is_empty():
            existing = loaded
    last_sync: date | None = None
    if ctx.catalog_store is not None:
        sync_dates = [
            wm.latest_business_date
            for key in ("macro_us_indicator_vintages", "rate_us_yield_daily")
            if (wm := ctx.catalog_store.get_watermark(key)) is not None
            and wm.latest_business_date is not None
        ]
        if sync_dates:
            last_sync = min(sync_dates)
    with adapter:
        raw = adapter.sync_alfred_incremental(
            list(FRED_INDICATORS),
            target_date=target_date,
            existing_frame=existing,
            last_sync_date=last_sync,
        )
    result = split_us_macro_and_rate_yields(raw, reference_store=ctx.reference_store)
    ctx.fred_wave_cache.clear()
    ctx.fred_wave_cache[target_date] = result
    return result


def _is_fred_handler_available(ctx: IngestionRuntimeContext) -> bool:
    if ctx.source_settings is None:
        return ctx.source_registry.has("fred", FredMacroSyncPort)
    return bool(
        ctx.source_settings.fred_api_key
        or ctx.source_registry.has("fred", FredMacroSyncPort)
        or ctx.source_settings.tushare_token
    )


def _ingest_us_fred_dataset(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    dataset_key: str,
    pair_index: int,
) -> WaveFetchBatch:
    pair = _sync_fred_wave_pair(ctx, target_date)
    if pair is None:
        return WaveFetchBatch(
            frame=empty_lake_frame(dataset_key),
            partition_key="all",
            source="fred_alfred",
            degraded_reason="fred_api_key_unconfigured",
            optional_skip=True,
        )
    return WaveFetchBatch(
        frame=pair[pair_index],
        partition_key="all",
        source="fred_alfred",
        merge_existing=True,
    )


def _bootstrap_fred_pair(
    ctx: BootstrapRuntimeContext,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    def _fetch() -> tuple[pl.DataFrame, pl.DataFrame]:
        adapter = ctx.source_registry.try_get("fred", FredMacroSyncPort)
        if adapter is None:
            raw_us = pl.DataFrame()
        else:
            with adapter:
                raw_us = adapter.fetch_alfred_vintages(
                    list(FRED_INDICATORS),
                    start_date=ctx.full_start.isoformat(),
                    end_date=ctx.full_end.isoformat(),
                )
        return split_us_macro_and_rate_yields(
            raw_us, reference_store=ctx.reference_store
        )

    return ctx.get_fred_split(_fetch)


def _ingest_crypto_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    start_d, end_d = _cross_wave_window(target_date)
    client = ctx.try_source("binance", BinanceKlinesClientPort)
    if client is None:
        return WaveFetchBatch(
            frame=empty_lake_frame("crypto_bar_daily"),
            partition_key=str(end_d.year),
            source="binance_vision",
            degraded_reason="binance_source_unregistered",
            optional_skip=True,
        )
    frame = fetch_crypto_bar_daily_range(
        start_date=start_d,
        end_date=end_d,
        reference_store=ctx.reference_store,
        client=client,
    )
    return WaveFetchBatch(
        frame=frame,
        partition_key=str(end_d.year),
        source="binance_vision",
        optional_skip=frame.is_empty(),
    )


def _ingest_fut_global_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    start_d, end_d = _cross_wave_window(target_date)
    yahoo_client = ctx.try_source("yahoo", YahooChartClientPort)
    if yahoo_client is None:
        return WaveFetchBatch(
            frame=empty_lake_frame("fut_global_bar_daily"),
            partition_key=str(end_d.year),
            source="yahoo_chart",
            degraded_reason="yahoo_source_unregistered",
            optional_skip=True,
        )
    frame = fetch_fut_global_bar_daily_range(
        start_date=start_d,
        end_date=end_d,
        reference_store=ctx.reference_store,
        yahoo_client=yahoo_client,
    )
    return WaveFetchBatch(
        frame=frame,
        partition_key=str(end_d.year),
        source="yahoo_chart",
        optional_skip=frame.is_empty(),
    )


def _ingest_fut_cn_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    prior_cn_dom = load_prior_cn_futures_dominant_contracts(
        ctx.lake_reader, before_date=target_date
    )
    return ctx.run_tushare(
        "fut_cn_bar_daily",
        lambda c: fetch_fut_cn_bar_daily_range(
            client=c,
            start_date=target_date,
            end_date=target_date,
            reference_store=ref,
            prior_dominant_contracts=prior_cn_dom,
        ),
        partition_key=str(target_date.year),
    )


def _ingest_fut_basis_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    ts_settings = ctx.require_tushare_settings()
    prior_dom = _load_prior_dominant_contracts(
        ctx.lake_reader, before_date=target_date, reference_store=ref
    )
    persisted_fut_cn = load_persisted_cn_futures_range(
        ctx.lake_reader, start_date=target_date, end_date=target_date
    )

    def _fetch(client: TushareClient) -> pl.DataFrame:
        spot = fetch_index_daily_range(
            client=client,
            start_date=target_date,
            end_date=target_date,
            reference_store=ref,
        )
        if persisted_fut_cn is not None and not persisted_fut_cn.is_empty():
            derived = derive_index_futures_basis_from_cn_bars(
                settings=ts_settings,
                client=client,
                fut_cn_bars=persisted_fut_cn,
                spot_index_daily=spot,
                reference_store=ref,
                prior_dominant_contracts=prior_dom,
            )
            if not derived.is_empty():
                return derived
        return _call_fetch_index_futures_basis(
            settings=ts_settings,
            client=client,
            start_date=target_date,
            end_date=target_date,
            spot_index_daily=spot,
            reference_store=ref,
            prior_dominant_contracts=prior_dom,
        )

    return ctx.run_tushare(
        "fut_index_basis_daily",
        _fetch,
        partition_key="all",
    )


def _ingest_idx_global_window(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    start_d: date,
    end_d: date,
    partition_year: int,
    finalize_non_trading: bool = False,
) -> WaveFetchBatch:
    provenance: list[str] = []
    yahoo_client = ctx.try_source("yahoo", YahooChartClientPort)
    batch = ctx.run_tushare(
        "idx_global_bar_daily",
        lambda c: fetch_index_global_range(
            client=c,
            start_date=start_d,
            end_date=end_d,
            reference_store=ctx.reference_store,
            yahoo_client=yahoo_client,
            provenance_out=provenance,
        ),
        partition_key=str(partition_year),
        trade_date=target_date,
    )
    source_label = "+".join(provenance) if provenance else batch.source
    updated = replace(batch, source=source_label)
    if finalize_non_trading:
        return finalize_non_trading_index_batch(updated)
    return replace(updated, optional_skip=updated.frame.is_empty())


def _ingest_fx_day(ctx: IngestionRuntimeContext, target_date: date) -> WaveFetchBatch:
    start_d, end_d = _cross_wave_window(target_date)
    provenance: list[str] = []
    td_client = ctx.try_source("twelvedata", TwelveDataClientPort)
    yahoo_client = ctx.try_source("yahoo", YahooChartClientPort)
    batch = ctx.run_tushare(
        "fx_bar_daily",
        lambda c: fetch_fx_bar_daily_range(
            client=c,
            reference_store=ctx.reference_store,
            start_date=start_d,
            end_date=end_d,
            options=CrossMarketFetchOptions(
                twelvedata_client=td_client,
                yahoo_client=yahoo_client,
                provenance_out=provenance,
            ),
        ),
        partition_key=str(end_d.year),
        source="tushare_fxcm",
        trade_date=target_date,
    )
    source_label = "+".join(provenance) if provenance else batch.source
    return replace(batch, source=source_label, optional_skip=batch.frame.is_empty())


def _ingest_commodity_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    start_d, end_d = _cross_wave_window(target_date)
    provenance: list[str] = []
    td_client = ctx.try_source("twelvedata", TwelveDataClientPort)
    batch = ctx.run_tushare(
        "commodity_spot_bar_daily",
        lambda c: fetch_commodity_spot_bar_daily_range(
            client=c,
            reference_store=ctx.reference_store,
            start_date=start_d,
            end_date=end_d,
            options=CrossMarketFetchOptions(
                twelvedata_client=td_client,
                include_sge=True,
                provenance_out=provenance,
            ),
        ),
        partition_key=str(end_d.year),
        source="tushare_fxcm",
        trade_date=target_date,
    )
    source_label = "+".join(provenance) if provenance else batch.source
    return replace(batch, source=source_label, optional_skip=batch.frame.is_empty())


def _bootstrap_fut_cn_year(ctx: BootstrapRuntimeContext, year: int) -> pl.DataFrame:
    def _load_full() -> pl.DataFrame:
        bounds = clamped_dataset_range("fut_cn_bar_daily", ctx.full_start, ctx.full_end)
        if bounds is None:
            return empty_lake_frame("fut_cn_bar_daily")
        prior_cn_dom = load_prior_cn_futures_dominant_contracts(
            ctx.resolve_reader(), before_date=bounds[0]
        )
        return ctx.run_tushare(
            lambda c: fetch_fut_cn_bar_daily_range(
                client=c,
                start_date=bounds[0],
                end_date=bounds[1],
                reference_store=ctx.reference_store,
                prior_dominant_contracts=prior_cn_dom,
            ),
            "fut_cn_bar_daily",
        )

    frame = ctx.get_yearly_slice("fut_cn_bar_daily", year, _load_full)
    if not frame.is_empty():
        ctx.acc_fut_cn_by_year[year] = frame
    return frame


def _bootstrap_basis(ctx: BootstrapRuntimeContext, _year: int) -> pl.DataFrame:
    bounds = clamped_dataset_range(
        "fut_index_basis_daily", ctx.full_start, ctx.full_end
    )
    if bounds is None:
        return empty_lake_frame("fut_index_basis_daily")
    full_start, full_end = bounds
    lake_reader = ctx.resolve_reader()
    persisted_fut_cn = load_bootstrap_cn_futures(
        fut_cn_by_year=ctx.acc_fut_cn_by_year,
        expected_years=ctx.expected_years,
        lake_reader=lake_reader,
        date_range=bounds,
    )
    with (
        ctx.field_omission_context(
            ctx.catalog_store, dataset_key="fut_index_basis_daily"
        ),
        ctx.make_tushare_client(ctx.source_settings) as client,
    ):
        spot_frames: list[pl.DataFrame] = [
            f for f in ctx.acc_index_by_year.values() if not f.is_empty()
        ]
        missing_years = [
            y for y in ctx.expected_years if y not in ctx.fetched_index_years
        ]
        available_parts = (
            set(lake_reader.list_partitions("idx_bar_daily"))
            if lake_reader is not None
            else set()
        )
        uncovered_years: list[int] = []
        for year in missing_years:
            if lake_reader is not None and str(year) in available_parts:
                part = lake_reader.read_partition("idx_bar_daily", str(year))
                if not part.is_empty():
                    spot_frames.append(part)
                    continue
            uncovered_years.append(year)
        today = ctx.today_fn()
        for year in uncovered_years:
            y_start = date(year, 1, 1)
            y_end = min(date(year, 12, 31), today)
            if y_start <= y_end:
                fetched = fetch_index_daily_range(
                    client=client,
                    start_date=y_start,
                    end_date=y_end,
                    reference_store=ctx.reference_store,
                )
                if not fetched.is_empty():
                    spot_frames.append(fetched)
        spot = (
            pl.concat(spot_frames, how="diagonal_relaxed")
            if spot_frames
            else pl.DataFrame()
        )
        if persisted_fut_cn is not None and not persisted_fut_cn.is_empty():
            derived = derive_index_futures_basis_from_cn_bars(
                settings=ctx.source_settings,
                client=client,
                fut_cn_bars=persisted_fut_cn,
                spot_index_daily=spot,
                reference_store=ctx.reference_store,
            )
            if not derived.is_empty():
                return derived
        return _call_fetch_index_futures_basis(
            settings=ctx.source_settings,
            client=client,
            start_date=full_start,
            end_date=full_end,
            spot_index_daily=spot,
            reference_store=ctx.reference_store,
        )


def _bootstrap_cn_rate(ctx: BootstrapRuntimeContext, _year: int) -> pl.DataFrame:
    provider = ctx.source_registry.try_get("cn_bond", CnBondYieldProviderPort)
    if provider is None:
        return empty_lake_frame("rate_cn_yield_daily")
    return shape_cn_bond_yield_to_rate_daily(
        provider.fetch(start_date=ctx.full_start, end_date=ctx.full_end).frame,
        reference_store=ctx.reference_store,
    )


def _bootstrap_crypto_year(ctx: BootstrapRuntimeContext, year: int) -> pl.DataFrame:
    def _load_full() -> pl.DataFrame:
        bounds = clamped_dataset_range("crypto_bar_daily", ctx.full_start, ctx.full_end)
        if bounds is None:
            return empty_lake_frame("crypto_bar_daily")
        client = ctx.source_registry.try_get("binance", BinanceKlinesClientPort)
        if client is None:
            return empty_lake_frame("crypto_bar_daily")
        return fetch_crypto_bar_daily_range(
            start_date=bounds[0],
            end_date=bounds[1],
            reference_store=ctx.reference_store,
            client=client,
        )

    return ctx.get_yearly_slice("crypto_bar_daily", year, _load_full)


def _bootstrap_fut_global_year(ctx: BootstrapRuntimeContext, year: int) -> pl.DataFrame:
    def _load_full() -> pl.DataFrame:
        yahoo_client = ctx.source_registry.try_get("yahoo", YahooChartClientPort)
        if yahoo_client is None:
            return empty_lake_frame("fut_global_bar_daily")
        return fetch_fut_global_bar_daily_range(
            start_date=ctx.full_start,
            end_date=ctx.full_end,
            reference_store=ctx.reference_store,
            yahoo_client=yahoo_client,
        )

    return ctx.get_yearly_slice("fut_global_bar_daily", year, _load_full)


CROSS_MARKET_MACRO_DESCRIPTORS: Final[tuple[DatasetIngestionDescriptor, ...]] = (
    make_descriptor(
        "rate_cn_yield_daily",
        required_sources=("cn_bond",),
        extract_and_shape=lambda ctx, d: ingest_cn_rate_day(
            ctx, d, allow_empty_lake_skip=True
        ),
        wave_overrides={
            "wave3": lambda ctx, d: ingest_cn_rate_day(
                ctx, d, allow_empty_lake_skip=False
            ),
        },
        bootstrap_handler=_bootstrap_cn_rate,
    ),
    make_descriptor(
        "macro_cn_indicator_vintages",
        required_sources=("tushare",),
        availability_predicate=lambda _ctx: True,
        extract_and_shape=_ingest_cn_macro_day,
        wave_overrides={"wave3": _ingest_cn_macro_day},
        wave_override_predicates={"wave3": lambda _ctx: True},
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_cn_macro_series_range(
                client=c,
                start_date=ctx.full_start,
                end_date=ctx.full_end,
                catalog_store=ctx.catalog_store,
                reference_store=ctx.reference_store,
            ),
            "macro_cn_indicator_vintages",
        ),
    ),
    make_descriptor(
        "macro_us_indicator_vintages",
        required_sources=("fred",),
        availability_predicate=_is_fred_handler_available,
        extract_and_shape=lambda ctx, d: _ingest_us_fred_dataset(
            ctx, d, dataset_key="macro_us_indicator_vintages", pair_index=0
        ),
        bootstrap_handler=lambda ctx, _y: _bootstrap_fred_pair(ctx)[0],
    ),
    make_descriptor(
        "rate_us_yield_daily",
        required_sources=("fred",),
        availability_predicate=_is_fred_handler_available,
        extract_and_shape=lambda ctx, d: _ingest_us_fred_dataset(
            ctx, d, dataset_key="rate_us_yield_daily", pair_index=1
        ),
        bootstrap_handler=lambda ctx, _y: _bootstrap_fred_pair(ctx)[1],
    ),
    make_descriptor(
        "fut_cn_bar_daily",
        required_sources=("tushare",),
        extract_and_shape=_ingest_fut_cn_day,
        bootstrap_handler=_bootstrap_fut_cn_year,
    ),
    make_descriptor(
        "fut_global_bar_daily",
        required_sources=("yahoo",),
        extract_and_shape=_ingest_fut_global_day,
        bootstrap_handler=_bootstrap_fut_global_year,
    ),
    make_descriptor(
        "fut_index_basis_daily",
        required_sources=("tushare",),
        extract_and_shape=_ingest_fut_basis_day,
        bootstrap_handler=_bootstrap_basis,
    ),
    make_descriptor(
        "idx_global_bar_daily",
        required_sources=("tushare", "yahoo"),
        extract_and_shape=lambda ctx, d: _ingest_idx_global_window(
            ctx,
            d,
            start_d=_cross_wave_window(d)[0],
            end_d=_cross_wave_window(d)[1],
            partition_year=_cross_wave_window(d)[1].year,
        ),
        wave_overrides={
            "wave4": lambda ctx, d: _ingest_idx_global_window(
                ctx,
                d,
                start_d=_cross_wave_window(d)[0],
                end_d=_cross_wave_window(d)[1],
                partition_year=_cross_wave_window(d)[1].year,
            ),
            "weekly": lambda ctx, d: _ingest_idx_global_window(
                ctx,
                d,
                start_d=d - timedelta(days=CROSS_MARKET_WAVE_LOOKBACK_DAYS),
                end_d=d,
                partition_year=d.year,
                finalize_non_trading=True,
            ),
        },
        bootstrap_handler=lambda ctx, y: ctx.get_yearly_slice(
            "idx_global_bar_daily",
            y,
            lambda: ctx.run_tushare(
                lambda c: fetch_index_global_range(
                    client=c,
                    start_date=ctx.full_start,
                    end_date=ctx.full_end,
                    reference_store=ctx.reference_store,
                    yahoo_client=ctx.source_registry.try_get(
                        "yahoo", YahooChartClientPort
                    ),
                ),
                "idx_global_bar_daily",
            ),
        ),
    ),
    make_descriptor(
        "fx_bar_daily",
        required_sources=("tushare", "twelvedata", "yahoo"),
        extract_and_shape=_ingest_fx_day,
        bootstrap_handler=lambda ctx, y: ctx.get_yearly_slice(
            "fx_bar_daily",
            y,
            lambda: ctx.run_tushare(
                lambda c: fetch_fx_bar_daily_range(
                    client=c,
                    reference_store=ctx.reference_store,
                    start_date=ctx.full_start,
                    end_date=ctx.full_end,
                    options=CrossMarketFetchOptions(
                        twelvedata_client=ctx.source_registry.try_get(
                            "twelvedata", TwelveDataClientPort
                        ),
                        yahoo_client=ctx.source_registry.try_get(
                            "yahoo", YahooChartClientPort
                        ),
                    ),
                ),
                "fx_bar_daily",
            ),
        ),
    ),
    make_descriptor(
        "commodity_spot_bar_daily",
        required_sources=("tushare", "twelvedata"),
        extract_and_shape=_ingest_commodity_day,
        bootstrap_handler=lambda ctx, y: ctx.get_yearly_slice(
            "commodity_spot_bar_daily",
            y,
            lambda: ctx.run_tushare(
                lambda c: fetch_commodity_spot_bar_daily_range(
                    client=c,
                    reference_store=ctx.reference_store,
                    start_date=ctx.full_start,
                    end_date=ctx.full_end,
                    options=CrossMarketFetchOptions(
                        twelvedata_client=ctx.source_registry.try_get(
                            "twelvedata", TwelveDataClientPort
                        ),
                        include_sge=True,
                    ),
                ),
                "commodity_spot_bar_daily",
            ),
        ),
    ),
    make_descriptor(
        "crypto_bar_daily",
        required_sources=("binance",),
        extract_and_shape=_ingest_crypto_day,
        bootstrap_handler=_bootstrap_crypto_year,
    ),
)
