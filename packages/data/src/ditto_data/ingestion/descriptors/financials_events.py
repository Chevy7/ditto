"""Declarative ingestion descriptors for financials & corporate events (9 tables)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.descriptors.types import (
    BootstrapRuntimeContext,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    make_descriptor,
)
from ditto_data.ingestion.fetchers.corporate_events import (
    ShareFloatFetchOptions,
    fetch_corp_equity_pledge_weekly_dates,
    fetch_ref_dividend_history,
    fetch_ref_dividend_range,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
    ref_dividend_window_start,
)
from ditto_data.ingestion.fetchers.financials import (
    fetch_equity_earnings_events_range,
    fetch_equity_fina_indicator_year,
    fetch_equity_financial_raw_year,
    fetch_equity_financial_ttm_from_raw,
)
from ditto_data.ingestion.fetchers.financials_incremental import (
    TtmIncrementalOptions,
    fetch_equity_financial_raw_recent_periods,
    fetch_equity_financial_raw_window,
    fetch_equity_financial_ttm_incremental,
)
from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.protocols import SourceId
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "FINANCIALS_EVENTS_DESCRIPTORS",
    "fetch_share_float_bootstrap",
]

_FINANCIAL_WAVE_LOOKBACK_DAYS: Final[int] = 14
_EVENT_WAVE_LOOKBACK_DAYS: Final[int] = 7
_MONTHLY_TTM_FINA_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "deducted_net_profit_q",
    "deducted_net_profit_ttm",
    "deducted_net_profit_yoy_q",
    "fcff_q",
    "fcff_ttm",
    "roe_q",
    "gross_margin",
    "net_margin",
    "debt_to_assets",
    "current_ratio",
    "bps",
    "ocf_per_share",
    "roe_delta_yoy",
    "roe_stability_8q",
    "operating_leverage_yoy",
    "earnings_smoothness_8q",
    "growth_stability_8q",
)


def _holder_number_lookback_days(
    catalog_store: LakeCatalogStore | None, target_date: date
) -> int:
    """Per ``local-214`` D3: ``max(14d, today - last_watermark + 7d)``."""
    if catalog_store is None:
        return 14
    wm = catalog_store.get_watermark("corp_holder_count_events")
    if wm is None or wm.latest_business_date is None:
        return 14
    gap = (target_date - wm.latest_business_date).days
    return max(14, gap + 7)


def fetch_share_float_bootstrap(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    full_start: date,
    full_end: date,
) -> pl.DataFrame:
    """
    Bootstrap ``corp_share_unlock_events`` including upcoming ``[full_end+1d, +365d]``.

    Appends future unlock dates already announced on or before ``full_end``
    (``ann_date <= full_end``) using 30-day bisected chunks.
    """
    hist = fetch_smart_share_float_range(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        start_date=full_start,
        end_date=full_end,
        options=ShareFloatFetchOptions(chunk_days=30, max_ann_date=full_end),
    )
    upcoming = fetch_smart_share_float_range(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        start_date=full_end + timedelta(days=1),
        end_date=full_end + timedelta(days=365),
        options=ShareFloatFetchOptions(chunk_days=30, max_ann_date=full_end),
    )
    parts = [df for df in (hist, upcoming) if not df.is_empty()]
    if not parts:
        return empty_lake_frame("corp_share_unlock_events")
    if len(parts) == 1:
        return parts[0]
    return pl.concat(parts, how="vertical").unique(
        subset=[
            "instrument_id",
            "ann_date",
            "unlock_date",
            "holder_name",
            "share_type",
        ],
        keep="last",
    )


def _ingest_corp_dividend(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    if ctx.catalog_store is None:
        msg = "LakeCatalogStore is required for corp_dividend_events ingestion"
        raise ValueError(msg)
    win_start = ref_dividend_window_start(ctx.catalog_store, target_date)
    batch = ctx.run_tushare(
        "corp_dividend_events",
        lambda c: fetch_ref_dividend_range(
            client=c,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            target_date=target_date,
            since=win_start,
        ),
        partition_key="all",
    )
    if batch.optional_skip:
        return batch
    return replace(batch, replace_window=("imp_ann_date", win_start, target_date))


def _ingest_pledge_weekly(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    pass_trade_date: bool = False,
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    week_days = ref.list_trading_days(
        target_date - timedelta(days=10), target_date
    ) or [target_date]
    return ctx.run_tushare(
        "corp_equity_pledge_weekly",
        lambda c: fetch_corp_equity_pledge_weekly_dates(
            client=c,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            trade_dates=week_days,
        ),
        partition_key=str(target_date.year),
        trade_date=target_date if pass_trade_date else None,
    )


def _bootstrap_fin_statement_year(
    ctx: BootstrapRuntimeContext, year: int
) -> pl.DataFrame:
    with (
        ctx.field_omission_context(
            ctx.catalog_store, dataset_key="fin_statement_vintages"
        ),
        ctx.borrow_tushare_client(ctx.source_settings) as client,
    ):
        raw_y, fina_y = fetch_equity_financial_raw_year(
            client=client,
            reference_store=ctx.reference_store,
            catalog_store=ctx.catalog_store,
            year=year,
        )
    ctx.fetched_fin_years.add(year)
    if not raw_y.is_empty():
        ctx.acc_fin_raw_by_year[year] = raw_y
    if not fina_y.is_empty():
        ctx.acc_fina_ind_by_year[year] = fina_y
    return raw_y


def _bootstrap_fin_metric_ttm(ctx: BootstrapRuntimeContext, _year: int) -> pl.DataFrame:
    expected_years = list(range(max(2007, ctx.start_year - 2), ctx.end_year + 1))
    raw_frames = [f for f in ctx.acc_fin_raw_by_year.values() if not f.is_empty()]
    fina_frames = [f for f in ctx.acc_fina_ind_by_year.values() if not f.is_empty()]
    missing_years = [y for y in expected_years if y not in ctx.fetched_fin_years]
    lake_reader = ctx.resolve_reader()
    available_parts = (
        set(lake_reader.list_partitions("fin_statement_vintages"))
        if lake_reader is not None
        else set()
    )
    reloaded_years: list[int] = []
    unfetched_years: list[int] = []
    for year in missing_years:
        if lake_reader is not None and str(year) in available_parts:
            part = lake_reader.read_partition("fin_statement_vintages", str(year))
            if not part.is_empty():
                raw_frames.append(part)
                reloaded_years.append(year)
                continue
        unfetched_years.append(year)
    if reloaded_years or unfetched_years:
        with (
            ctx.dataset_tier_context("fin_metric_vintages"),
            ctx.borrow_tushare_client(ctx.source_settings) as client,
        ):
            for year in reloaded_years:
                fina_y = fetch_equity_fina_indicator_year(
                    client=client,
                    reference_store=ctx.reference_store,
                    catalog_store=ctx.catalog_store,
                    year=year,
                )
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
            for year in unfetched_years:
                raw_y, fina_y = fetch_equity_financial_raw_year(
                    client=client,
                    reference_store=ctx.reference_store,
                    catalog_store=ctx.catalog_store,
                    year=year,
                )
                if not raw_y.is_empty():
                    raw_frames.append(raw_y)
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
    return fetch_equity_financial_ttm_from_raw(
        raw_frames=raw_frames,
        fina_frames=fina_frames,
        reference_store=ctx.reference_store,
        catalog_store=ctx.catalog_store,
    )


FINANCIALS_EVENTS_DESCRIPTORS: Final[tuple[DatasetIngestionDescriptor, ...]] = (
    make_descriptor(
        "fin_statement_vintages",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "fin_statement_vintages",
            lambda c: fetch_equity_financial_raw_window(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_FINANCIAL_WAVE_LOOKBACK_DAYS),
                end_date=d,
                lake_reader=ctx.lake_reader,
            ),
            partition_key=str(d.year),
        ),
        wave_overrides={
            "monthly": lambda ctx, d: ctx.run_tushare(
                "fin_statement_vintages",
                lambda c: fetch_equity_financial_raw_recent_periods(
                    client=c,
                    reference_store=ctx.require_reference_store(),
                    catalog_store=ctx.catalog_store,
                    target_date=d,
                    period_count=8,
                    lake_reader=ctx.lake_reader,
                ),
                partition_key=str(d.year),
                trade_date=d,
            ),
        },
        bootstrap_handler=_bootstrap_fin_statement_year,
    ),
    make_descriptor(
        "fin_metric_vintages",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "fin_metric_vintages",
            lambda c: fetch_equity_financial_ttm_incremental(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                target_date=d,
                lake_reader=ctx.lake_reader,
                options=TtmIncrementalOptions(
                    lookback_days=_FINANCIAL_WAVE_LOOKBACK_DAYS
                ),
            ),
            partition_key="all",
        ),
        wave_overrides={
            "monthly": lambda ctx, d: replace(
                ctx.run_tushare(
                    "fin_metric_vintages",
                    lambda c: fetch_equity_financial_ttm_incremental(
                        client=c,
                        reference_store=ctx.require_reference_store(),
                        catalog_store=ctx.catalog_store,
                        target_date=d,
                        lake_reader=ctx.lake_reader,
                        options=TtmIncrementalOptions(
                            period_count=12, rebuild_all=True
                        ),
                    ),
                    partition_key="all",
                    trade_date=d,
                ),
                coalesce_columns=_MONTHLY_TTM_FINA_COALESCE_COLUMNS,
            ),
        },
        bootstrap_handler=_bootstrap_fin_metric_ttm,
    ),
    make_descriptor(
        "fin_earnings_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "fin_earnings_events",
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                start_date=ctx.full_start,
                end_date=ctx.full_end,
            ),
            "fin_earnings_events",
        ),
    ),
    make_descriptor(
        "corp_dividend_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=_ingest_corp_dividend,
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_ref_dividend_history(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                start_date=ctx.full_start,
                end_date=ctx.full_end,
            ),
            "corp_dividend_events",
        ),
    ),
    make_descriptor(
        "corp_repurchase_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "corp_repurchase_events",
            lambda c: fetch_smart_repurchase_range(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_smart_repurchase_range(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                start_date=ctx.full_start,
                end_date=ctx.full_end,
            ),
            "corp_repurchase_events",
        ),
    ),
    make_descriptor(
        "corp_share_unlock_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "corp_share_unlock_events",
            lambda c: fetch_smart_share_float_range(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
                options=ShareFloatFetchOptions(by_ann_date=True),
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_share_float_bootstrap(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                full_start=ctx.full_start,
                full_end=ctx.full_end,
            ),
            "corp_share_unlock_events",
        ),
    ),
    make_descriptor(
        "corp_holder_count_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "corp_holder_count_events",
            lambda c: fetch_smart_holder_window(
                settings=ctx.require_tushare_settings(),
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                target_date=d,
                kind="number",
                lookback_days=_holder_number_lookback_days(ctx.catalog_store, d),
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_smart_holder_window(
                settings=ctx.source_settings,
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                target_date=ctx.full_end,
                kind="number",
                lookback_days=max(1, (ctx.full_end - ctx.full_start).days),
            ),
            "corp_holder_count_events",
        ),
    ),
    make_descriptor(
        "corp_insider_trade_events",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "corp_insider_trade_events",
            lambda c: fetch_smart_holder_window(
                settings=ctx.require_tushare_settings(),
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                target_date=d,
                kind="trade",
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_smart_holder_window(
                settings=ctx.source_settings,
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                target_date=ctx.full_end,
                kind="trade",
                lookback_days=max(1, (ctx.full_end - ctx.full_start).days),
            ),
            "corp_insider_trade_events",
        ),
    ),
    make_descriptor(
        "corp_equity_pledge_weekly",
        required_sources=(SourceId.TUSHARE,),
        extract_and_shape=_ingest_pledge_weekly,
        wave_overrides={
            "weekly": lambda ctx, d: _ingest_pledge_weekly(
                ctx, d, pass_trade_date=True
            ),
        },
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_corp_equity_pledge_weekly_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="corp_equity_pledge_weekly"),
            ),
            "corp_equity_pledge_weekly",
        ),
    ),
)
