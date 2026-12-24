"""Declarative descriptors for ETFs, convertible bonds, repo, & CN indices (10)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import Final

import polars as pl

from ditto_data.ingestion.descriptors.equities import (
    fetch_c0_bars_eltdx_emergency,
    fetch_c0_fallback_batch,
    has_c0_fallback_source,
)
from ditto_data.ingestion.descriptors.types import (
    BootstrapRuntimeContext,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    make_descriptor,
)
from ditto_data.ingestion.fetchers.convertible_bonds import (
    fetch_cb_bar_daily_dates,
    fetch_rate_exchange_repo_daily_dates,
)
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_smart_industry_flow_dates,
    fetch_smart_industry_flow_day,
)
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_dividend_range,
    fetch_etf_nav_daily_dates,
)
from ditto_data.ingestion.fetchers.etfs_normalize import ETF_NAV_COALESCE_COLUMNS
from ditto_data.ingestion.fetchers.indices_futures import (
    fetch_index_daily_fuyao,
    fetch_index_daily_range,
    fetch_index_valuation_range,
    fetch_index_weights_range,
    fetch_ref_industry_member,
)
from ditto_data.lake.schemas import empty_lake_frame

__all__ = [
    "ETF_CB_INDEX_DESCRIPTORS",
    "finalize_non_trading_index_batch",
]

_ETF_DIVIDEND_LOOKBACK_DAYS: Final[int] = 90
_ETF_REREAD_SESSIONS: Final[int] = 3
_INDEX_WEIGHTS_LOOKBACK_DAYS: Final[int] = 35


def finalize_non_trading_index_batch(batch: WaveFetchBatch) -> WaveFetchBatch:
    """Normalize partition key or optional_skip for non-trading-day index fetches."""
    if batch.frame.is_empty():
        return WaveFetchBatch(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=True,
        )
    max_td = batch.frame.get_column("trade_date").max()
    part_key = str(max_td.year) if isinstance(max_td, date) else batch.partition_key
    return WaveFetchBatch(
        frame=batch.frame,
        partition_key=part_key,
        source=batch.source,
        degraded_reason=batch.degraded_reason,
        optional_skip=batch.optional_skip,
    )


def _ingest_etf_bar_daily(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    if (
        not ctx.has_tushare
        or (ctx.fallback_guard is not None and ctx.fallback_guard.is_enabled())
    ) and ctx.eltdx_emergency_adapter is not None:
        return fetch_c0_bars_eltdx_emergency(
            dataset_key="etf_bar_daily",
            eltdx_adapter=ctx.eltdx_emergency_adapter,
            reference_store=ref,
            target_date=target_date,
            fallback_guard=ctx.fallback_guard,
            lake_reader=ctx.lake_reader,
            today=ctx.today_fn(),
        )
    return ctx.run_tushare(
        "etf_bar_daily",
        lambda c: fetch_etf_bar_daily_dates(
            client=c,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            trade_dates=(target_date,),
            lake_reader=ctx.lake_reader,
        ),
        partition_key=str(target_date.year),
    )


def _bootstrap_etf_bar_quarter(
    ctx: BootstrapRuntimeContext, year: int, quarter: int
) -> pl.DataFrame:
    start_month = (quarter - 1) * 3 + 1
    end_month = quarter * 3
    q_days = [
        d
        for d in ctx.open_days(year, dataset_key="etf_bar_daily")
        if start_month <= d.month <= end_month
    ]
    if not q_days:
        return empty_lake_frame("etf_bar_daily")
    with (
        ctx.dataset_tier_context("etf_bar_daily"),
        ctx.field_omission_context(ctx.catalog_store, dataset_key="etf_bar_daily"),
        ctx.borrow_tushare_client(ctx.source_settings) as client,
    ):
        return fetch_etf_bar_daily_dates(
            client=client,
            reference_store=ctx.reference_store,
            catalog_store=ctx.catalog_store,
            trade_dates=q_days,
            lake_reader=ctx.resolve_reader(),
        )


def _ingest_etf_nav_sessions(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    sessions: tuple[date, ...],
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    ts_settings = ctx.require_tushare_settings()
    with (
        ctx.field_omission_guard("etf_nav_daily", trade_date=target_date),
        ctx.borrow_tushare_client(ts_settings) as client,
    ):
        frame = fetch_etf_nav_daily_dates(
            client=client,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            trade_dates=sessions,
            lake_reader=ctx.lake_reader,
            coalesce_existing=True,
        )
    partition_year = str(sessions[-1].year) if sessions else str(target_date.year)
    return WaveFetchBatch(
        frame=frame,
        partition_key=partition_year,
        source="tushare",
        coalesce_columns=ETF_NAV_COALESCE_COLUMNS,
    )


def _ingest_idx_bar_daily(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    if not ctx.has_tushare or (
        ctx.fallback_guard is not None and ctx.fallback_guard.is_enabled()
    ):
        return fetch_c0_fallback_batch(
            ctx,
            dataset_key="idx_bar_daily",
            target_date=target_date,
            fuyao_fetch_fn=lambda src: fetch_index_daily_fuyao(
                fuyao_source=src,
                target_date=target_date,
                reference_store=ref,
            ),
        )
    is_open = ctx.is_cn_open_day(target_date)
    win_start = target_date if is_open else target_date - timedelta(days=7)
    batch = ctx.run_tushare(
        "idx_bar_daily",
        lambda c: fetch_index_daily_range(
            client=c,
            start_date=win_start,
            end_date=target_date,
            include_sw_daily=True,
            reference_store=ref,
        ),
        partition_key=str(target_date.year),
    )
    return batch if is_open else finalize_non_trading_index_batch(batch)


def _bootstrap_idx_bar_year(ctx: BootstrapRuntimeContext, year: int) -> pl.DataFrame:
    y_start = date(year, 1, 1)
    y_end = min(date(year, 12, 31), ctx.today_fn())
    frame = ctx.run_tushare(
        lambda c: fetch_index_daily_range(
            client=c,
            start_date=y_start,
            end_date=y_end,
            include_sw_daily=True,
            reference_store=ctx.reference_store,
        ),
        "idx_bar_daily",
    )
    ctx.fetched_index_years.add(year)
    if not frame.is_empty():
        ctx.acc_index_by_year[year] = frame
    return frame


ETF_CB_INDEX_DESCRIPTORS: Final[tuple[DatasetIngestionDescriptor, ...]] = (
    make_descriptor(
        "etf_bar_daily",
        required_sources=("tushare",),
        availability_predicate=lambda ctx: (
            ctx.has_tushare
            or (
                ctx.fallback_guard is not None
                and ctx.eltdx_emergency_adapter is not None
            )
        ),
        extract_and_shape=_ingest_etf_bar_daily,
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_etf_bar_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y),
                lake_reader=ctx.resolve_reader(),
            ),
            "etf_bar_daily",
        ),
        quarterly_bootstrap_handler=_bootstrap_etf_bar_quarter,
    ),
    make_descriptor(
        "etf_nav_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: replace(
            ctx.run_tushare(
                "etf_nav_daily",
                lambda c: fetch_etf_nav_daily_dates(
                    client=c,
                    reference_store=ctx.require_reference_store(),
                    catalog_store=ctx.catalog_store,
                    trade_dates=ctx.recent_sessions_inclusive(d, _ETF_REREAD_SESSIONS),
                    lake_reader=ctx.lake_reader,
                    coalesce_existing=True,
                ),
                partition_key=str(d.year),
            ),
            coalesce_columns=ETF_NAV_COALESCE_COLUMNS,
        ),
        wave_overrides={
            "wave3": lambda ctx, d: _ingest_etf_nav_sessions(
                ctx,
                d,
                sessions=ctx.recent_sessions_inclusive(d, _ETF_REREAD_SESSIONS),
            ),
            "wave4": lambda ctx, d: _ingest_etf_nav_sessions(
                ctx,
                d,
                sessions=ctx.previous_sessions(d, _ETF_REREAD_SESSIONS),
            ),
        },
        wave_override_predicates={
            "wave3": lambda ctx: ctx.has_tushare and ctx.reference_store is not None,
            "wave4": lambda ctx: ctx.has_tushare and ctx.reference_store is not None,
        },
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_etf_nav_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y),
                lake_reader=ctx.resolve_reader(),
            ),
            "etf_nav_daily",
        ),
    ),
    make_descriptor(
        "etf_dividend_events",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "etf_dividend_events",
            lambda c: fetch_etf_dividend_range(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_ETF_DIVIDEND_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_etf_dividend_range(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                start_date=ctx.full_start,
                end_date=ctx.full_end,
            ),
            "etf_dividend_events",
        ),
    ),
    make_descriptor(
        "cb_bar_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "cb_bar_daily",
            lambda c: fetch_cb_bar_daily_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_cb_bar_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                trade_dates=ctx.reference_store.list_trading_days(*ctx.year_bounds(y)),
            ),
            "cb_bar_daily",
        ),
    ),
    make_descriptor(
        "rate_exchange_repo_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "rate_exchange_repo_daily",
            lambda c: fetch_rate_exchange_repo_daily_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_rate_exchange_repo_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                trade_dates=ctx.reference_store.list_trading_days(*ctx.year_bounds(y)),
            ),
            "rate_exchange_repo_daily",
        ),
    ),
    make_descriptor(
        "idx_bar_daily",
        required_sources=("tushare",),
        availability_predicate=lambda ctx: (
            ctx.has_tushare or has_c0_fallback_source(ctx)
        ),
        extract_and_shape=_ingest_idx_bar_daily,
        bootstrap_handler=_bootstrap_idx_bar_year,
    ),
    make_descriptor(
        "idx_valuation_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "idx_valuation_daily",
            lambda c: fetch_index_valuation_range(
                client=c,
                start_date=d,
                end_date=d,
                include_sw_daily=True,
                reference_store=ctx.require_reference_store(),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_index_valuation_range(
                client=c,
                start_date=ctx.year_bounds(y)[0],
                end_date=ctx.year_bounds(y)[1],
                include_sw_daily=True,
                reference_store=ctx.reference_store,
            ),
            "idx_valuation_daily",
        ),
    ),
    make_descriptor(
        "idx_constituent_weight_monthly",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "idx_constituent_weight_monthly",
            lambda c: fetch_index_weights_range(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_INDEX_WEIGHTS_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_index_weights_range(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                start_date=ctx.year_bounds(y)[0],
                end_date=ctx.year_bounds(y)[1],
            ),
            "idx_constituent_weight_monthly",
        ),
    ),
    make_descriptor(
        "idx_sector_moneyflow_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "idx_sector_moneyflow_daily",
            lambda c: fetch_smart_industry_flow_day(
                settings=ctx.require_tushare_settings(),
                client=c,
                target_date=d,
                reference_store=ctx.require_reference_store(),
            ),
            partition_key=str(d.year),
            source="tushare_ths",
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_smart_industry_flow_dates(
                settings=ctx.source_settings,
                client=c,
                trade_dates=ctx.open_days(y, dataset_key="idx_sector_moneyflow_daily"),
                reference_store=ctx.reference_store,
            ),
            "idx_sector_moneyflow_daily",
        ),
    ),
    make_descriptor(
        "ref_industry_intervals",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, _d: ctx.run_tushare(
            "ref_industry_intervals",
            lambda c: fetch_ref_industry_member(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_ref_industry_member(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
            ),
            "ref_industry_intervals",
        ),
    ),
)
