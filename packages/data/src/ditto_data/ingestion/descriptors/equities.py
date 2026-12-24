"""Declarative descriptors for A-share equities & security intervals (9 tables)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import date, datetime
from typing import Final, Literal

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.errors.network import DataSourceError
from ditto_data.ingestion.descriptors.types import (
    BootstrapRuntimeContext,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    make_descriptor,
)
from ditto_data.ingestion.fetchers.equities import (
    fetch_equity_cyq_perf_dates,
    fetch_equity_daily_basic_dates,
    fetch_equity_daily_dates,
    fetch_equity_daily_fuyao,
    fetch_equity_moneyflow_dates,
    fetch_ref_security_status_intervals,
)
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_eq_margin_daily_dates,
    fetch_ref_margin_eligibility_intervals,
    fetch_smart_limit_list_dates,
    fetch_smart_top_list_inst_dates,
)
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS, empty_lake_frame
from ditto_data.sources.protocols import FuyaoEmergencySourcePort

__all__ = [
    "EQUITY_DESCRIPTORS",
    "fetch_c0_bars_eltdx_emergency",
    "fetch_c0_fallback_batch",
    "has_c0_fallback_source",
]

_MARGIN_REREAD_SESSIONS: Final[int] = 3
_EQ_MARGIN_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "margin_buy_balance",
    "margin_buy_amount",
    "margin_repay_amount",
    "short_sell_balance",
    "short_sell_volume",
    "short_sell_balance_shares",
    "total_margin_short_balance",
)


def _latest_local_adj_factors(
    lake_reader: LakePartitionReader | None,
    dataset_key: str,
    target_date: date,
) -> dict[int, float]:
    if lake_reader is None or dataset_key not in {"eq_bar_daily", "etf_bar_daily"}:
        return {}
    parts = [
        p
        for p in (str(target_date.year), str(target_date.year - 1))
        if p in lake_reader.list_partitions(dataset_key)
    ]
    if not parts:
        return {}
    try:
        df = (
            lake_reader.scan_dataset(
                dataset_key,
                partition_keys=parts,
                columns=["instrument_id", "trade_date", "adj_factor"],
            )
            .filter(pl.col("trade_date") <= target_date)
            .sort(["instrument_id", "trade_date"])
            .group_by("instrument_id")
            .agg(pl.col("adj_factor").drop_nulls().last().alias("adj_factor"))
            .collect()
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return {}
    out: dict[int, float] = {}
    for row in df.iter_rows(named=True):
        val = row.get("adj_factor")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            out[int(row["instrument_id"])] = float(val)
    return out


def _normalize_eltdx_bar_date(raw: object) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    return None


def _extract_eltdx_bar_for_date(
    bars: Iterable[object],
    target_date: date,
) -> tuple[object | None, float | None]:
    dated_bars: list[tuple[date, object]] = []
    for bar in bars:
        b_date = _normalize_eltdx_bar_date(getattr(bar, "trade_date", None))
        if b_date is not None:
            dated_bars.append((b_date, bar))
    dated_bars.sort(key=lambda item: item[0])
    matched = None
    prior_close: float | None = None
    for b_date, bar in dated_bars:
        if b_date < target_date:
            prior_close = float(getattr(bar, "close", 0.0) or 0.0) or prior_close
        elif b_date == target_date:
            matched = bar
            break
    return matched, prior_close


def _shape_eltdx_emergency_row(
    *,
    dataset_key: Literal["eq_bar_daily", "etf_bar_daily", "idx_bar_daily"],
    instrument_id: int,
    target_date: date,
    matched: object,
    prior_close: float | None,
    adj_factor: float,
) -> dict[str, object]:
    close_px = float(getattr(matched, "close", 0.0) or 0.0)
    open_px = float(getattr(matched, "open", close_px) or close_px)
    high_px = float(getattr(matched, "high", max(open_px, close_px)) or close_px)
    low_px = float(getattr(matched, "low", min(open_px, close_px)) or close_px)
    raw_vol = getattr(matched, "volume_shares", None)
    if raw_vol is None:
        raw_vol = getattr(matched, "volume", 0.0)
    raw_amt = getattr(matched, "amount_cny", None)
    if raw_amt is None:
        raw_amt = getattr(matched, "amount", 0.0)
    volume = float(raw_vol or 0.0)
    amount = float(raw_amt or 0.0)
    pre_close = prior_close if prior_close is not None else open_px
    row: dict[str, object] = {
        "instrument_id": instrument_id,
        "trade_date": target_date,
        "open": open_px,
        "high": high_px,
        "low": low_px,
        "close": close_px,
        "pre_close": pre_close,
        "volume": volume,
        "amount": amount,
    }
    if dataset_key == "eq_bar_daily":
        row.update(
            {
                "adj_factor": adj_factor,
                "up_limit": None,
                "down_limit": None,
                "limit_rule": "emergency_eltdx",
                "limit_source": "eltdx_emergency",
                "is_suspended": volume <= 0.0,
                "adj_status": "OK",
            }
        )
    elif dataset_key == "etf_bar_daily":
        row.update(
            {
                "adj_factor": adj_factor,
                "up_limit": None,
                "down_limit": None,
                "is_suspended": volume <= 0.0,
                "adj_status": "OK",
            }
        )
    elif dataset_key == "idx_bar_daily":
        row["change_rate"] = (
            (close_px - pre_close) / pre_close if pre_close > 0.0 else None
        )
    return row


def fetch_c0_bars_eltdx_emergency(
    *,
    dataset_key: Literal["eq_bar_daily", "etf_bar_daily", "idx_bar_daily"],
    eltdx_adapter: object,
    reference_store: ReferenceReaderPort,
    target_date: date,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    lake_reader: LakePartitionReader | None = None,
    today: date | None = None,
) -> WaveFetchBatch:
    """
    Emergency C0 OHLCV fetch via local eltdx direct quote servers + cached adj.

    Stamps ``source="eltdx_emergency"`` and carries forward the latest local
    ``adj_factor`` without rewriting sealed history.
    """
    fetch_fn = getattr(eltdx_adapter, "fetch_daily_bars", None)
    if not callable(fetch_fn):
        raise DataSourceError(
            "eltdx emergency adapter does not support fetch_daily_bars for "
            f"{dataset_key}",
            source="eltdx_emergency",
        )
    target_asset = {
        "eq_bar_daily": "stock",
        "etf_bar_daily": "etf",
        "idx_bar_daily": "index",
    }[dataset_key]
    instruments = [
        inst
        for inst in reference_store.list_instruments()
        if inst.asset_class == target_asset
        and (inst.delist_date is None or inst.delist_date >= target_date)
    ]
    adj_map = _latest_local_adj_factors(lake_reader, dataset_key, target_date)
    ref_today = today if today is not None else target_date
    lookback_count = min(200, max(10, (ref_today - target_date).days + 5))
    rows: list[dict[str, object]] = []
    for inst in instruments:
        try:
            bars = fetch_fn(inst.ts_code, count=lookback_count)
        except Exception as exc:
            logger.debug(
                "eltdx emergency daily bar fetch failed",
                event="eltdx_emergency_bar_fetch_failed",
                ts_code=inst.ts_code,
                error=failure_detail(exc),
            )
            continue
        matched, prior_close = _extract_eltdx_bar_for_date(bars, target_date)
        if matched is None:
            continue
        rows.append(
            _shape_eltdx_emergency_row(
                dataset_key=dataset_key,
                instrument_id=inst.instrument_id,
                target_date=target_date,
                matched=matched,
                prior_close=prior_close,
                adj_factor=adj_map.get(inst.instrument_id, 1.0),
            )
        )

    frame = (
        pl.DataFrame(rows, schema=LAKE_SCHEMAS[dataset_key])
        if rows
        else empty_lake_frame(dataset_key)
    )
    fb_reason = (
        fallback_guard.get_state().reason
        if fallback_guard is not None
        else "operator_emergency"
    )
    return WaveFetchBatch(
        frame=frame,
        partition_key=str(target_date.year),
        source="eltdx_emergency",
        degraded_reason=(
            f"eltdx_emergency_fallback: {fb_reason or 'primary_unavailable'}"
        ),
    )


def _fetch_fuyao_batch(
    ctx: IngestionRuntimeContext,
    *,
    dataset_key: str,
    fallback_guard: FuyaoEmergencyFallbackGuard,
    target_date: date,
    fetch_fn: Callable[[FuyaoEmergencySourcePort], pl.DataFrame],
    tag_fallback: bool = False,
) -> WaveFetchBatch:
    fb_state = fallback_guard.get_state()
    if not fb_state.enabled:
        raise DataSourceError(
            f"Fuyao emergency fallback is standby (not enabled) for {dataset_key}",
            source="fuyao_fallback",
        )
    fuyao_source = ctx.try_source("fuyao", FuyaoEmergencySourcePort)
    if fuyao_source is None:
        raise DataSourceError(
            f"Fuyao emergency source is not registered for {dataset_key}",
            source="fuyao_fallback",
        )
    reason = f"fuyao_emergency_fallback: {fb_state.reason or 'operator_enabled'}"
    frame = fetch_fn(fuyao_source)
    if tag_fallback:
        frame = fallback_guard.tag_fallback_frame(frame)
    return WaveFetchBatch(
        frame=frame,
        partition_key=str(target_date.year),
        source="fuyao_fallback",
        degraded_reason=reason,
    )


def has_c0_fallback_source(ctx: IngestionRuntimeContext) -> bool:
    """Return whether a C0 emergency fallback path (Fuyao or eltdx) is wired."""
    if ctx.fallback_guard is None:
        return False
    has_fuyao = bool(
        (ctx.source_settings is not None and ctx.source_settings.fuyao_api_key)
        or ctx.source_registry.has("fuyao", FuyaoEmergencySourcePort)
    )
    return has_fuyao or ctx.eltdx_emergency_adapter is not None


def fetch_c0_fallback_batch(
    ctx: IngestionRuntimeContext,
    *,
    dataset_key: Literal["eq_bar_daily", "idx_bar_daily"],
    target_date: date,
    fuyao_fetch_fn: Callable[[FuyaoEmergencySourcePort], pl.DataFrame],
) -> WaveFetchBatch:
    """Execute C0 emergency fallback preferring Fuyao then local eltdx."""
    guard = ctx.fallback_guard
    if guard is None:
        raise DataSourceError(
            f"Emergency fallback guard not configured for {dataset_key}",
            source="fuyao_fallback",
        )
    has_fuyao = bool(
        (ctx.source_settings is not None and ctx.source_settings.fuyao_api_key)
        or ctx.source_registry.has("fuyao", FuyaoEmergencySourcePort)
    )
    if has_fuyao:
        try:
            batch = _fetch_fuyao_batch(
                ctx,
                dataset_key=dataset_key,
                fallback_guard=guard,
                target_date=target_date,
                fetch_fn=fuyao_fetch_fn,
                tag_fallback=False,
            )
            if not batch.frame.is_empty() or ctx.eltdx_emergency_adapter is None:
                return batch
        except Exception:
            if ctx.eltdx_emergency_adapter is None:
                raise
    if ctx.eltdx_emergency_adapter is not None:
        return fetch_c0_bars_eltdx_emergency(
            dataset_key=dataset_key,
            eltdx_adapter=ctx.eltdx_emergency_adapter,
            reference_store=ctx.require_reference_store(),
            target_date=target_date,
            fallback_guard=guard,
            lake_reader=ctx.lake_reader,
            today=ctx.today_fn(),
        )
    return _fetch_fuyao_batch(
        ctx,
        dataset_key=dataset_key,
        fallback_guard=guard,
        target_date=target_date,
        fetch_fn=fuyao_fetch_fn,
        tag_fallback=False,
    )


def _ingest_eq_bar_daily(
    ctx: IngestionRuntimeContext, target_date: date
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    if not ctx.has_tushare or (
        ctx.fallback_guard is not None and ctx.fallback_guard.is_enabled()
    ):
        return fetch_c0_fallback_batch(
            ctx,
            dataset_key="eq_bar_daily",
            target_date=target_date,
            fuyao_fetch_fn=lambda src: fetch_equity_daily_fuyao(
                fuyao_source=src,
                reference_store=ref,
                catalog_store=ctx.catalog_store,
                target_date=target_date,
            ),
        )
    return ctx.run_tushare(
        "eq_bar_daily",
        lambda c: fetch_equity_daily_dates(
            client=c,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            trade_dates=(target_date,),
            lake_reader=ctx.lake_reader,
        ),
        partition_key=str(target_date.year),
    )


def _bootstrap_eq_bar_quarter(
    ctx: BootstrapRuntimeContext, year: int, quarter: int
) -> pl.DataFrame:
    start_month = (quarter - 1) * 3 + 1
    end_month = quarter * 3
    q_days = [
        d
        for d in ctx.open_days(year, dataset_key="eq_bar_daily")
        if start_month <= d.month <= end_month
    ]
    if not q_days:
        return empty_lake_frame("eq_bar_daily")
    with (
        ctx.dataset_tier_context("eq_bar_daily"),
        ctx.field_omission_context(ctx.catalog_store, dataset_key="eq_bar_daily"),
        ctx.borrow_tushare_client(ctx.source_settings) as client,
    ):
        return fetch_equity_daily_dates(
            client=client,
            reference_store=ctx.reference_store,
            catalog_store=ctx.catalog_store,
            trade_dates=q_days,
            lake_reader=ctx.resolve_reader(),
        )


def _ingest_eq_margin_daily(
    ctx: IngestionRuntimeContext,
    target_date: date,
    *,
    pass_trade_date: bool = False,
) -> WaveFetchBatch:
    ref = ctx.require_reference_store()
    sessions = ctx.previous_sessions(target_date, _MARGIN_REREAD_SESSIONS)
    batch = ctx.run_tushare(
        "eq_margin_daily",
        lambda c: fetch_eq_margin_daily_dates(
            client=c,
            reference_store=ref,
            catalog_store=ctx.catalog_store,
            trade_dates=sessions,
        ),
        partition_key=str(target_date.year),
        trade_date=target_date if pass_trade_date else None,
    )
    return replace(batch, coalesce_columns=_EQ_MARGIN_COALESCE_COLUMNS)


EQUITY_DESCRIPTORS: Final[tuple[DatasetIngestionDescriptor, ...]] = (
    make_descriptor(
        "eq_bar_daily",
        required_sources=("tushare",),
        availability_predicate=lambda ctx: (
            ctx.has_tushare or has_c0_fallback_source(ctx)
        ),
        extract_and_shape=_ingest_eq_bar_daily,
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_equity_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y),
                lake_reader=ctx.resolve_reader(),
            ),
            "eq_bar_daily",
        ),
        quarterly_bootstrap_handler=_bootstrap_eq_bar_quarter,
    ),
    make_descriptor(
        "eq_valuation_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "eq_valuation_daily",
            lambda c: fetch_equity_daily_basic_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
                lake_reader=ctx.lake_reader,
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_equity_daily_basic_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y),
                lake_reader=ctx.resolve_reader(),
            ),
            "eq_valuation_daily",
        ),
    ),
    make_descriptor(
        "eq_moneyflow_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "eq_moneyflow_daily",
            lambda c: fetch_equity_moneyflow_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_equity_moneyflow_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="eq_moneyflow_daily"),
            ),
            "eq_moneyflow_daily",
        ),
    ),
    make_descriptor(
        "eq_chip_distribution_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "eq_chip_distribution_daily",
            lambda c: fetch_equity_cyq_perf_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_equity_cyq_perf_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="eq_chip_distribution_daily"),
            ),
            "eq_chip_distribution_daily",
        ),
    ),
    make_descriptor(
        "eq_limit_hit_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "eq_limit_hit_daily",
            lambda c: fetch_smart_limit_list_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_smart_limit_list_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="eq_limit_hit_daily"),
            ),
            "eq_limit_hit_daily",
        ),
    ),
    make_descriptor(
        "eq_dragon_tiger_seat_daily",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "eq_dragon_tiger_seat_daily",
            lambda c: fetch_smart_top_list_inst_dates(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_smart_top_list_inst_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="eq_dragon_tiger_seat_daily"),
            ),
            "eq_dragon_tiger_seat_daily",
        ),
    ),
    make_descriptor(
        "eq_margin_daily",
        required_sources=("tushare",),
        extract_and_shape=_ingest_eq_margin_daily,
        wave_overrides={
            "wave4": lambda ctx, d: _ingest_eq_margin_daily(
                ctx, d, pass_trade_date=True
            ),
        },
        bootstrap_handler=lambda ctx, y: ctx.run_tushare(
            lambda c: fetch_eq_margin_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.open_days(y, dataset_key="eq_margin_daily"),
            ),
            "eq_margin_daily",
        ),
    ),
    make_descriptor(
        "ref_security_status_intervals",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "ref_security_status_intervals",
            lambda c: fetch_ref_security_status_intervals(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=(d,),
                existing_st_ids=ctx.load_open_interval_ids(
                    "ref_security_status_intervals",
                    flag_col="is_st",
                ),
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_ref_security_status_intervals(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
            ),
            "ref_security_status_intervals",
        ),
    ),
    make_descriptor(
        "ref_margin_eligibility_intervals",
        required_sources=("tushare",),
        extract_and_shape=lambda ctx, d: ctx.run_tushare(
            "ref_margin_eligibility_intervals",
            lambda c: fetch_ref_margin_eligibility_intervals(
                client=c,
                reference_store=ctx.require_reference_store(),
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.previous_sessions(d, _MARGIN_REREAD_SESSIONS),
                existing_active_ids=ctx.load_open_interval_ids(
                    "ref_margin_eligibility_intervals",
                    flag_col="is_margin_buy_eligible",
                ),
            ),
            partition_key="all",
        ),
        bootstrap_handler=lambda ctx, _y: ctx.run_tushare(
            lambda c: fetch_ref_margin_eligibility_intervals(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=ctx.reference_store.list_trading_days(
                    max(ctx.full_start, date(2010, 3, 31)), ctx.full_end
                ),
            ),
            "ref_margin_eligibility_intervals",
        ),
    ),
)
