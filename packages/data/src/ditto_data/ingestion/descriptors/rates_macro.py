"""Declarative descriptors for CN/US sovereign rates and macro vintages (4 tables)."""

from __future__ import annotations

import inspect
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.macro_indicators import FRED_INDICATORS
from ditto_data.errors.network import (
    EmptyLakeBondCurveUnavailableError,
    SourceConfigurationError,
    SourceFetchError,
)
from ditto_data.ingestion.descriptors.types import (
    BootstrapRuntimeContext,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    make_descriptor,
)
from ditto_data.ingestion.fetchers.cn_macro import (
    fetch_cn_macro_series_range,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.protocols import (
    CnBondYieldProviderPort,
    CnBondYieldResultPort,
    FredMacroSyncPort,
    SourceId,
)

__all__ = [
    "RATES_MACRO_DESCRIPTORS",
    "ingest_cn_rate_day",
]

_CN_MACRO_WAVE_LOOKBACK_DAYS: Final[int] = 95
_MAX_FRED_CACHE_DATES: Final[int] = 4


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
    id_to_vc = reference_store.get_tickers_by_ids(ids)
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


def _invoke_cn_bond_fetch(
    provider: CnBondYieldProviderPort,
    *,
    effective_target: date,
    prior_frame: pl.DataFrame | None,
    consecutive_carry_days: int,
) -> CnBondYieldResultPort:
    fetch_params = inspect.signature(provider.fetch).parameters
    has_carry = "carry_forward_days_used" in fetch_params
    if prior_frame is not None and has_carry:
        return provider.fetch(
            start_date=effective_target,
            end_date=effective_target,
            prior_frame=prior_frame,
            carry_forward_days_used=consecutive_carry_days,
        )
    if prior_frame is not None:
        return provider.fetch(
            start_date=effective_target,
            end_date=effective_target,
            prior_frame=prior_frame,
        )
    if has_carry:
        return provider.fetch(
            start_date=effective_target,
            end_date=effective_target,
            carry_forward_days_used=consecutive_carry_days,
        )
    return provider.fetch(start_date=effective_target, end_date=effective_target)


def ingest_cn_rate_day(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    allow_empty_lake_skip: bool = True,
) -> WaveFetchBatch:
    """Ingest China sovereign bond yields with 5-session carry-forward guard."""
    provider = ctx.try_source(SourceId.CN_BOND, CnBondYieldProviderPort)
    if provider is None:
        if not allow_empty_lake_skip:
            raise SourceConfigurationError(
                "CN bond yield provider is required for strict rate_cn_yield_daily wave"
            )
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
    try:
        result = _invoke_cn_bond_fetch(
            provider,
            effective_target=effective_target,
            prior_frame=prior_frame,
            consecutive_carry_days=consecutive_carry_days,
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
    frame = result.frame
    provider_used = str(result.provider_used)
    degraded_reason = result.degraded_reason
    # An earlier backfill can own the watermark source even when the latest
    # business date is today. Never delete tenors based on the watermark.
    run = (
        ctx.catalog_store.latest_day_write("rate_cn_yield_daily", effective_target)
        if ctx.catalog_store is not None
        else None
    )
    replace_window = None
    if run and run.status == "degraded" and run.source.endswith("_carry_forward"):
        replace_window = ("trade_date", effective_target, effective_target)
    elif provider_used.endswith("_carry_forward") and prior_frame is not None:
        # An outage on a repeated read cannot turn existing same-day quotes
        # into placeholders or import extra stale tenors from previous dates.
        same_day = prior_frame.filter(pl.col("obs_date") == effective_target)
        if not same_day.is_empty():
            if run is None:
                raise SourceFetchError(
                    "Missing same-day curve receipt during outage",
                    source="cn_bond_yield",
                )
            provider_used = run.source
            frame = same_day
    shaped = shape_cn_bond_yield_to_rate_daily(
        frame, reference_store=ctx.reference_store
    )
    return WaveFetchBatch(
        frame=shaped,
        partition_key="all",
        source=provider_used,
        degraded_reason=degraded_reason,
        replace_window=replace_window,
    )


def _ingest_cn_macro_day(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    if not ctx.has_tushare:
        return WaveFetchBatch(
            frame=empty_lake_frame("macro_cn_indicator_vintages"),
            partition_key="all",
            source=SourceId.TUSHARE,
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
    return WaveFetchBatch(frame=frame, partition_key="all", source=SourceId.TUSHARE)


_FRED_PAIR_SIZE: Final[int] = 2


def _read_fred_wave_cache(
    ctx: IngestionRuntimeContext,
    target_date: date,
    pair_index: int,
) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    cached = ctx.fred_wave_cache.get(target_date)
    if cached is None:
        return None
    macro_df, rate_df, consumed = cached
    if pair_index not in consumed:
        consumed.add(pair_index)
        if len(consumed) >= _FRED_PAIR_SIZE:
            ctx.fred_wave_cache.pop(target_date, None)
        return macro_df, rate_df
    # Same pair_index requested again -> retry or new wave; evict stale entry.
    ctx.fred_wave_cache.pop(target_date, None)
    return None


def _sync_fred_wave_pair(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    pair_index: int,
) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    """
    Fetch paired ``(macro_us, rate_us)`` frames once per ``target_date`` wave.

    Serialized by ``ctx.fred_wave_lock`` so concurrent Wave 4 / Weekly threads
    share a single upstream ALFRED sync without closing the registry-owned
    ``FredMacroSyncPort`` singleton. Tracks consumed pair indices so retries,
    Wave 2/3 recovery, and ``force=True`` re-runs always re-fetch fresh data.
    """
    with ctx.fred_wave_lock:
        cached = _read_fred_wave_cache(ctx, target_date, pair_index)
        if cached is not None:
            return cached
        adapter = ctx.try_source(SourceId.FRED, FredMacroSyncPort)
        if adapter is None:
            if ctx.source_settings is not None and ctx.source_settings.fred_api_key:
                raise SourceConfigurationError(
                    "FRED API key is configured but SourceId.FRED is not "
                    "registered in SourceRegistry"
                )
            return None
        existing: pl.DataFrame | None = None
        if ctx.lake_reader is not None and "all" in ctx.lake_reader.list_partitions(
            "macro_us_indicator_vintages"
        ):
            loaded = ctx.lake_reader.read_partition(
                "macro_us_indicator_vintages", "all"
            )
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
        raw = adapter.sync_alfred_incremental(
            list(FRED_INDICATORS),
            target_date=target_date,
            existing_frame=existing,
            last_sync_date=last_sync,
        )
        macro_df, rate_df = split_us_macro_and_rate_yields(
            raw, reference_store=ctx.reference_store
        )
        if len(ctx.fred_wave_cache) >= _MAX_FRED_CACHE_DATES:
            oldest = min(ctx.fred_wave_cache)
            ctx.fred_wave_cache.pop(oldest, None)
        ctx.fred_wave_cache[target_date] = (macro_df, rate_df, {pair_index})
        return macro_df, rate_df


def _is_fred_handler_available(ctx: IngestionRuntimeContext) -> bool:
    if ctx.source_settings is None:
        return ctx.source_registry.has(SourceId.FRED, FredMacroSyncPort)
    return bool(
        ctx.source_settings.fred_api_key
        or ctx.source_registry.has(SourceId.FRED, FredMacroSyncPort)
        or ctx.source_settings.tushare_token
    )


def _ingest_us_fred_dataset(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    dataset_key: str,
    pair_index: int,
) -> WaveFetchBatch:
    pair = _sync_fred_wave_pair(ctx, target_date, pair_index=pair_index)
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


def _bootstrap_cn_rate(ctx: BootstrapRuntimeContext, _year: int) -> pl.DataFrame:
    provider = ctx.source_registry.try_get(SourceId.CN_BOND, CnBondYieldProviderPort)
    if provider is None:
        raise SourceConfigurationError(
            "CN bond yield provider is required for rate_cn_yield_daily bootstrap"
        )
    return shape_cn_bond_yield_to_rate_daily(
        provider.fetch(start_date=ctx.full_start, end_date=ctx.full_end).frame,
        reference_store=ctx.reference_store,
    )


def _bootstrap_fred_pair(
    ctx: BootstrapRuntimeContext,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    def _fetch() -> tuple[pl.DataFrame, pl.DataFrame]:
        adapter = ctx.source_registry.try_get(SourceId.FRED, FredMacroSyncPort)
        if adapter is None:
            if ctx.source_settings.fred_api_key:
                raise SourceConfigurationError(
                    "FRED API key is configured but SourceId.FRED is not "
                    "registered in SourceRegistry"
                )
            raw_us = pl.DataFrame()
        else:
            raw_us = adapter.fetch_alfred_vintages(
                list(FRED_INDICATORS),
                start_date=ctx.full_start.isoformat(),
                end_date=ctx.full_end.isoformat(),
            )
        return split_us_macro_and_rate_yields(
            raw_us, reference_store=ctx.reference_store
        )

    return ctx.get_fred_split(_fetch)


RATES_MACRO_DESCRIPTORS: Final[tuple[DatasetIngestionDescriptor, ...]] = (
    make_descriptor(
        "rate_cn_yield_daily",
        required_sources=(SourceId.CN_BOND,),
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
        required_sources=(SourceId.TUSHARE,),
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
        required_sources=(SourceId.FRED,),
        availability_predicate=_is_fred_handler_available,
        extract_and_shape=lambda ctx, d: _ingest_us_fred_dataset(
            ctx, d, dataset_key="macro_us_indicator_vintages", pair_index=0
        ),
        bootstrap_handler=lambda ctx, _y: _bootstrap_fred_pair(ctx)[0],
        optional_bootstrap_source=SourceId.FRED,
    ),
    make_descriptor(
        "rate_us_yield_daily",
        required_sources=(SourceId.FRED,),
        availability_predicate=_is_fred_handler_available,
        extract_and_shape=lambda ctx, d: _ingest_us_fred_dataset(
            ctx, d, dataset_key="rate_us_yield_daily", pair_index=1
        ),
        bootstrap_handler=lambda ctx, _y: _bootstrap_fred_pair(ctx)[1],
        optional_bootstrap_source=SourceId.FRED,
    ),
)
