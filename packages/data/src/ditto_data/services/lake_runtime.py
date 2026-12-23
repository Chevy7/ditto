"""Data-layer runtime helpers for Data Layer v2 CLI, waves, bootstrap, and probe."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError
from ditto_data.ingestion.fetchers.cn_macro import (
    fetch_cn_macro_series_range,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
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
from ditto_data.ingestion.fetchers.crypto import fetch_crypto_bar_daily_range
from ditto_data.ingestion.fetchers.equities import (
    build_equity_adj_refetcher,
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
    fetch_smart_industry_flow_dates,
    fetch_smart_industry_flow_day,
    fetch_smart_limit_list_dates,
    fetch_smart_top_list_inst_dates,
)
from ditto_data.ingestion.fetchers.etfs import (
    build_etf_adj_refetcher,
    fetch_etf_bar_daily_dates,
    fetch_etf_dividend_range,
    fetch_etf_nav_daily_dates,
)
from ditto_data.ingestion.fetchers.etfs_normalize import ETF_NAV_COALESCE_COLUMNS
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
from ditto_data.ingestion.fetchers.futures import (
    fetch_fut_cn_bar_daily_range,
    fetch_fut_global_bar_daily_range,
)
from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
from ditto_data.ingestion.fetchers.indices_futures import (
    CORE_CN_INDICES,
    derive_index_futures_basis_from_cn_bars,
    fetch_index_daily_fuyao,
    fetch_index_daily_range,
    fetch_index_futures_basis_range,
    fetch_index_global_range,
    fetch_index_valuation_range,
    fetch_index_weights_range,
    fetch_ref_industry_member,
)
from ditto_data.ingestion.fetchers.macro_fx import (
    CrossMarketFetchOptions,
    fetch_commodity_spot_bar_daily_range,
    fetch_fx_bar_daily_range,
)
from ditto_data.ingestion.guards import (
    FuyaoEmergencyFallbackGuard,
    validate_explicit_data_roots,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.etf_rules import classify_etf_rules
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.price_limits import normalize_cn_equity_board
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS, empty_lake_frame
from ditto_data.lake.writer import (
    DEFAULT_WAVE_LOCK_TIMEOUT,
    LakePartitionWriter,
)
from ditto_data.quality.dividend_reconciliation import (
    CapitalChangeFetcherProtocol,
    DividendReconciliationReport,
    reconcile_dividends_with_eltdx,
)
from ditto_data.quality.dual_source_audit import (
    AdjResidualAuditReport,
    EldtxXdxrFetcherProtocol,
    audit_adj_factor_residuals_with_eltdx,
)
from ditto_data.quality.eltdx_market_sample_audit import (
    EldtxMarketAuditProtocol,
    MarketSampleAuditReport,
    audit_market_sample_with_eltdx,
)
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.binance import BinanceVisionClient
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldProvider,
    EmptyLakeBondCurveUnavailableError,
)
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.indicators import FRED_INDICATORS
from ditto_data.sources.fuyao.client import FuyaoClient
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.tushare.client import (
    TushareClient,
    observe_tushare_field_omissions,
)
from ditto_data.sources.tushare.proxy_probe import (
    ProxyProbeReport,
    TushareProxyProbe,
    is_permission_denied_error,
)
from ditto_data.sources.tushare.utils.aimd_limiter import (
    TushareTransportTelemetrySnapshot,
    get_tushare_transport_telemetry,
    register_circuit_open_listener,
    tushare_criticality_tier,
)
from ditto_data.sources.twelvedata import TwelveDataClient
from ditto_data.sources.yahoo import YahooChartClient

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_WEEKDAY_SATURDAY: Final[int] = 5


def _today() -> date:
    """Business ``today`` on the Shanghai wall clock, not the host timezone."""
    return datetime.now(_SHANGHAI_TZ).date()


__all__ = [
    "AUXILIARY_PERMISSION_DATASETS",
    "CANONICAL_BOOTSTRAP_DATASETS",
    "LakeBootstrapFetchers",
    "LakeRuntimeBundle",
    "TushareTransportTelemetrySnapshot",
    "WaveFetchBatch",
    "build_equity_adj_refetcher_for_settings",
    "build_etf_adj_refetcher_for_settings",
    "build_lake_bootstrap_fetchers",
    "build_lake_monthly_handlers",
    "build_lake_runtime",
    "build_lake_wave3_handlers",
    "build_lake_wave4_handlers",
    "build_lake_wave_handlers",
    "build_lake_weekly_handlers",
    "build_weekly_dividend_reconciler",
    "build_weekly_dual_source_auditor",
    "fetch_c0_bars_eltdx_emergency",
    "get_upstream_transport_telemetry",
    "refresh_instrument_master_and_aliases",
    "refresh_trading_calendar",
    "register_upstream_circuit_open_listener",
    "run_readonly_proxy_probe",
    "shared_tushare_wave_client",
    "sync_bse_code_aliases",
]

AUXILIARY_PERMISSION_DATASETS: Final[frozenset[str]] = frozenset(
    key
    for key, spec in LAKE_DATASET_SPECS.items()
    if spec.auxiliary_permission_degradable
)

_FINANCIAL_WAVE_LOOKBACK_DAYS: Final[int] = 14
_ETF_DIVIDEND_LOOKBACK_DAYS: Final[int] = 90
_EVENT_WAVE_LOOKBACK_DAYS: Final[int] = 7
# margin_detail publishes the previous session at 08:30, sometimes after 08:45,
# and an empty answer is stored as a finished session: three sessions are re-read
# so that a late answer is not final.
_MARGIN_REREAD_SESSIONS: Final[int] = 3
_ETF_WAVE4_REREAD_SESSIONS: Final[int] = 3
_INDEX_WEIGHTS_LOOKBACK_DAYS: Final[int] = 35
_CN_MACRO_WAVE_LOOKBACK_DAYS: Final[int] = 95
_FRED_WAVE_LOOKBACK_DAYS: Final[int] = 35


@dataclass(frozen=True, slots=True)
class WaveFetchBatch:
    """Data-layer batch returned by one Data Layer v2 wave fetch handler."""

    frame: pl.DataFrame
    partition_key: str
    source: str = "tushare"
    degraded_reason: str | None = None
    optional_skip: bool = False
    replace_window: tuple[str, date, date] | None = None
    merge_existing: bool = True
    coalesce_columns: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class LakeRuntimeBundle:
    """Assembled Tier 1 Parquet + Tier 2 SQLite runtime handles for explicit roots."""

    data_root: Path
    state_root: Path
    lake_root: Path
    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    partition_reader: LakePartitionReader
    hot_cache: LakeHotCache
    partition_writer: LakePartitionWriter
    query_service: LakeQueryService
    fallback_guard: FuyaoEmergencyFallbackGuard
    cn_bond_provider: CnBondYieldProvider


def build_lake_runtime(
    *,
    data_root: Path,
    state_root: Path,
    lock_timeout: float = DEFAULT_WAVE_LOCK_TIMEOUT,
) -> LakeRuntimeBundle:
    """Build Data Layer v2 storage/control services for explicit absolute roots."""
    validated_data, validated_state = validate_explicit_data_roots(
        data_root=data_root,
        state_root=state_root,
    )
    lake_root = validated_data / "lake"
    reference_store = ReferenceStore(validated_state)
    catalog_store = LakeCatalogStore(validated_state)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    writer = LakePartitionWriter(
        lake_root=lake_root,
        catalog_store=catalog_store,
        reference_store=reference_store,
        lock_timeout=lock_timeout,
    )
    query_svc = LakeQueryService(cache=cache, reference_store=reference_store)
    fallback = FuyaoEmergencyFallbackGuard(state_root=validated_state / "runtime")
    bond = CnBondYieldProvider(provider_mode="auto")
    return LakeRuntimeBundle(
        data_root=validated_data,
        state_root=validated_state,
        lake_root=lake_root,
        reference_store=reference_store,
        catalog_store=catalog_store,
        partition_reader=reader,
        hot_cache=cache,
        partition_writer=writer,
        query_service=query_svc,
        fallback_guard=fallback,
        cn_bond_provider=bond,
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
) -> WaveFetchBatch:
    """Emergency C0 OHLCV fetch via local eltdx direct quote servers + cached adj."""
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
    lookback_count = min(200, max(10, (_today() - target_date).days + 5))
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


@dataclass(frozen=True, slots=True)
class _C0EmergencyContext:
    ts_settings: DataSourceSettings
    fallback_guard: FuyaoEmergencyFallbackGuard | None
    reference_store: ReferenceReaderPort
    catalog_store: LakeCatalogStore
    lake_reader: LakePartitionReader | None
    eltdx_emergency_adapter: object | None


def _fetch_c0_fallback_batch(
    ctx: _C0EmergencyContext,
    *,
    dataset_key: Literal["eq_bar_daily", "idx_bar_daily"],
    target_date: date,
    fuyao_fetch_fn: Callable[[FuyaoSource], pl.DataFrame],
) -> WaveFetchBatch:
    guard = ctx.fallback_guard
    if guard is None:
        raise DataSourceError(
            f"Emergency fallback guard not configured for {dataset_key}",
            source="fuyao_fallback",
        )
    if ctx.ts_settings.fuyao_api_key:
        try:
            batch = _fetch_fuyao_batch(
                dataset_key=dataset_key,
                source_settings=ctx.ts_settings,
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
            reference_store=ctx.reference_store,
            target_date=target_date,
            fallback_guard=guard,
            lake_reader=ctx.lake_reader,
        )
    return _fetch_fuyao_batch(
        dataset_key=dataset_key,
        source_settings=ctx.ts_settings,
        fallback_guard=guard,
        target_date=target_date,
        fetch_fn=fuyao_fetch_fn,
        tag_fallback=False,
    )


def _build_c0_daily_handlers(
    ctx: _C0EmergencyContext,
    run_batch: Callable[..., WaveFetchBatch],
) -> tuple[
    Callable[[date], WaveFetchBatch],
    Callable[[date], WaveFetchBatch],
    Callable[[date], WaveFetchBatch],
]:
    def _equity_daily_batch(target_date: date) -> WaveFetchBatch:
        if ctx.fallback_guard is not None and ctx.fallback_guard.is_enabled():
            return _fetch_c0_fallback_batch(
                ctx,
                dataset_key="eq_bar_daily",
                target_date=target_date,
                fuyao_fetch_fn=lambda src: fetch_equity_daily_fuyao(
                    fuyao_source=src,
                    reference_store=ctx.reference_store,
                    catalog_store=ctx.catalog_store,
                    target_date=target_date,
                ),
            )
        return run_batch(
            "eq_bar_daily",
            lambda c: fetch_equity_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=(target_date,),
                lake_reader=ctx.lake_reader,
            ),
            partition_key=str(target_date.year),
        )

    def _etf_daily_batch(target_date: date) -> WaveFetchBatch:
        if (
            ctx.fallback_guard is not None
            and ctx.fallback_guard.is_enabled()
            and ctx.eltdx_emergency_adapter is not None
        ):
            return fetch_c0_bars_eltdx_emergency(
                dataset_key="etf_bar_daily",
                eltdx_adapter=ctx.eltdx_emergency_adapter,
                reference_store=ctx.reference_store,
                target_date=target_date,
                fallback_guard=ctx.fallback_guard,
                lake_reader=ctx.lake_reader,
            )
        return run_batch(
            "etf_bar_daily",
            lambda c: fetch_etf_bar_daily_dates(
                client=c,
                reference_store=ctx.reference_store,
                catalog_store=ctx.catalog_store,
                trade_dates=(target_date,),
                lake_reader=ctx.lake_reader,
            ),
            partition_key=str(target_date.year),
        )

    def _index_daily_batch(target_date: date) -> WaveFetchBatch:
        if ctx.fallback_guard is not None and ctx.fallback_guard.is_enabled():
            return _fetch_c0_fallback_batch(
                ctx,
                dataset_key="idx_bar_daily",
                target_date=target_date,
                fuyao_fetch_fn=lambda src: fetch_index_daily_fuyao(
                    fuyao_source=src,
                    target_date=target_date,
                    reference_store=ctx.reference_store,
                ),
            )
        is_open = _is_cn_open_day(ctx.reference_store, target_date)
        win_start = target_date if is_open else target_date - timedelta(days=7)
        batch = run_batch(
            "idx_bar_daily",
            lambda c: fetch_index_daily_range(
                client=c,
                start_date=win_start,
                end_date=target_date,
                include_sw_daily=True,
                reference_store=ctx.reference_store,
            ),
            partition_key=str(target_date.year),
        )
        return batch if is_open else _finalize_non_trading_index_batch(batch)

    return _equity_daily_batch, _etf_daily_batch, _index_daily_batch


def _fetch_fuyao_batch(
    *,
    dataset_key: str,
    source_settings: DataSourceSettings,
    fallback_guard: FuyaoEmergencyFallbackGuard,
    target_date: date,
    fetch_fn: Callable[[FuyaoSource], pl.DataFrame],
    tag_fallback: bool = False,
) -> WaveFetchBatch:
    fb_state = fallback_guard.get_state()
    if not fb_state.enabled:
        raise DataSourceError(
            f"Fuyao emergency fallback is standby (not enabled) for {dataset_key}",
            source="fuyao_fallback",
        )
    reason = f"fuyao_emergency_fallback: {fb_state.reason or 'operator_enabled'}"
    with FuyaoClient(
        base_url=source_settings.fuyao_base_url,
        api_key=source_settings.fuyao_api_key,
        timeout=source_settings.http_timeout,
    ) as fuyao_client:
        frame = fetch_fn(FuyaoSource(client=fuyao_client))
    if tag_fallback:
        frame = fallback_guard.tag_fallback_frame(frame)
    return WaveFetchBatch(
        frame=frame,
        partition_key=str(target_date.year),
        source="fuyao_fallback",
        degraded_reason=reason,
    )


_wave_shared_tushare_client: ContextVar[TushareClient | None] = ContextVar(
    "ditto_wave_shared_tushare_client", default=None
)


def register_upstream_circuit_open_listener(
    listener: Callable[[str], None],
) -> None:
    """Register callback notified when the shared upstream circuit breaker opens."""
    register_circuit_open_listener(listener)


def get_upstream_transport_telemetry() -> TushareTransportTelemetrySnapshot:
    """Return live process-wide AIMD concurrency and circuit breaker telemetry."""
    return get_tushare_transport_telemetry()


def _make_tushare_client(ts_settings: DataSourceSettings) -> TushareClient:
    """Create a TushareClient sharing the process-wide rate limiter when supported."""
    params = inspect.signature(TushareClient).parameters
    if "share_limiter" in params:
        return TushareClient(
            settings=ts_settings,
            token=ts_settings.tushare_token,
            share_limiter=True,
        )
    return TushareClient(settings=ts_settings, token=ts_settings.tushare_token)


@contextmanager
def shared_tushare_wave_client(
    ts_settings: DataSourceSettings | None,
) -> Generator[TushareClient | None]:
    """Share ONE ``TushareClient`` (HTTP pool + limiter) across a single wave run."""
    if ts_settings is None or not ts_settings.tushare_token:
        yield None
        return
    existing = _wave_shared_tushare_client.get()
    if existing is not None:
        yield existing
        return
    with _make_tushare_client(ts_settings) as client:
        token = _wave_shared_tushare_client.set(client)
        try:
            yield client
        finally:
            _wave_shared_tushare_client.reset(token)


@contextmanager
def _borrow_tushare_client(
    ts_settings: DataSourceSettings,
) -> Generator[TushareClient]:
    """Borrow active wave-scoped ``TushareClient`` or create a short-lived one."""
    shared = _wave_shared_tushare_client.get()
    if shared is not None:
        yield shared
        return
    with _make_tushare_client(ts_settings) as client:
        yield client


def _field_omission_context(
    catalog_store: LakeCatalogStore | None,
    *,
    dataset_key: str,
    trade_date: date | None = None,
) -> AbstractContextManager[None]:
    if catalog_store is None:
        return nullcontext()

    def _on_omitted(api_name: str, missing_fields: tuple[str, ...]) -> None:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset_key,
                trade_date=trade_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="UPSTREAM_FIELD_OMITTED",
                reason=(
                    f"{api_name} omitted requested fields: {', '.join(missing_fields)}"
                ),
                disposition="open",
            )
        )

    return observe_tushare_field_omissions(_on_omitted)


def _dataset_tier_context(dataset_key: str) -> AbstractContextManager[None]:
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if spec is None:
        return nullcontext()
    return tushare_criticality_tier(spec.criticality_tier)


def _run_tushare_wave_batch(
    *,
    ts_settings: DataSourceSettings,
    dataset_key: str,
    fn: Callable[[TushareClient], pl.DataFrame],
    partition_key: str,
    source: str = "tushare",
    catalog_store: LakeCatalogStore | None = None,
    trade_date: date | None = None,
) -> WaveFetchBatch:
    try:
        with (
            _dataset_tier_context(dataset_key),
            _field_omission_context(
                catalog_store, dataset_key=dataset_key, trade_date=trade_date
            ),
            _borrow_tushare_client(ts_settings) as client,
        ):
            frame = fn(client)
    except Exception as exc:
        if dataset_key in AUXILIARY_PERMISSION_DATASETS and is_permission_denied_error(
            exc
        ):
            return WaveFetchBatch(
                frame=empty_lake_frame(dataset_key),
                partition_key=partition_key,
                source=source,
                degraded_reason=f"tushare_permission_denied: {exc}",
                optional_skip=True,
            )
        raise
    return WaveFetchBatch(
        frame=frame,
        partition_key=partition_key,
        source=source,
    )


class _SettingsBoundRefetcher:
    """Lazy settings-bound refetcher supporting both single-symbol and batch calls."""

    def __init__(
        self,
        ts_settings: DataSourceSettings,
        builder: Callable[[TushareClient], Callable[[str], pl.DataFrame]],
    ) -> None:
        self._ts_settings = ts_settings
        self._builder = builder

    def __call__(self, ts_code: str) -> pl.DataFrame:
        with _borrow_tushare_client(self._ts_settings) as client:
            return self._builder(client)(ts_code)

    def refetch_batch(self, ts_codes: Sequence[str]) -> dict[str, pl.DataFrame]:
        with _borrow_tushare_client(self._ts_settings) as client:
            refetcher = self._builder(client)
            batch_fn = getattr(refetcher, "refetch_batch", None)
            if callable(batch_fn):
                res = batch_fn(ts_codes)
                if isinstance(res, Mapping):
                    return {
                        str(k): v for k, v in res.items() if isinstance(v, pl.DataFrame)
                    }
            return {code: refetcher(code) for code in dict.fromkeys(ts_codes)}


def build_equity_adj_refetcher_for_settings(
    source_settings: DataSourceSettings | None,
) -> Callable[[str], pl.DataFrame] | None:
    """Build a lazy multi-lane ``adj_factor`` refetcher for DQ gate."""
    if source_settings is None or not source_settings.tushare_token:
        return None
    return _SettingsBoundRefetcher(source_settings, build_equity_adj_refetcher)


def build_etf_adj_refetcher_for_settings(
    source_settings: DataSourceSettings | None,
) -> Callable[[str], pl.DataFrame] | None:
    """Build a lazy multi-lane ``fund_adj`` refetcher for DQ gate."""
    if source_settings is None or not source_settings.tushare_token:
        return None
    return _SettingsBoundRefetcher(source_settings, build_etf_adj_refetcher)


def _load_prior_dominant_contracts(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> dict[str, str]:
    """Read latest persisted ``dominant_contract`` per product before cutoff."""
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


def _is_cn_open_day(reference_store: ReferenceReaderPort, target_date: date) -> bool:
    try:
        return reference_store.is_trading_day(target_date)
    except LookupError:
        return target_date.weekday() < _WEEKDAY_SATURDAY


def _finalize_non_trading_index_batch(batch: WaveFetchBatch) -> WaveFetchBatch:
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


def _load_prior_cn_futures_dominant_contracts(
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


def _load_persisted_cn_futures_range(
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


def _ref_dividend_batch_for(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    ts_settings: DataSourceSettings,
    target_date: date,
) -> WaveFetchBatch:
    win_start = ref_dividend_window_start(catalog_store, target_date)
    batch = _run_tushare_wave_batch(
        ts_settings=ts_settings,
        dataset_key="corp_dividend_events",
        fn=lambda c: fetch_ref_dividend_range(
            client=c,
            reference_store=reference_store,
            catalog_store=catalog_store,
            target_date=target_date,
            since=win_start,
        ),
        partition_key="all",
        catalog_store=catalog_store,
    )
    if batch.optional_skip:
        return batch
    return WaveFetchBatch(
        frame=batch.frame,
        partition_key=batch.partition_key,
        source=batch.source,
        degraded_reason=batch.degraded_reason,
        optional_skip=False,
        replace_window=("imp_ann_date", win_start, target_date),
    )


def _pledge_weekly_batch_for(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    ts_settings: DataSourceSettings,
    target_date: date,
) -> WaveFetchBatch:
    week_days = reference_store.list_trading_days(
        target_date - timedelta(days=10), target_date
    ) or [target_date]
    return _run_tushare_wave_batch(
        ts_settings=ts_settings,
        dataset_key="corp_equity_pledge_weekly",
        fn=lambda c: fetch_corp_equity_pledge_weekly_dates(
            client=c,
            reference_store=reference_store,
            catalog_store=catalog_store,
            trade_dates=week_days,
        ),
        partition_key=str(target_date.year),
        catalog_store=catalog_store,
    )


def _run_cross_wave_with_provenance(
    *,
    ts_settings: DataSourceSettings,
    catalog_store: LakeCatalogStore,
    dataset_key: str,
    partition_key: str,
    default_source: str,
    fn: Callable[[TushareClient, list[str]], pl.DataFrame],
) -> WaveFetchBatch:
    provenance: list[str] = []
    batch = _run_tushare_wave_batch(
        ts_settings=ts_settings,
        dataset_key=dataset_key,
        fn=lambda c: fn(c, provenance),
        partition_key=partition_key,
        source=default_source,
        catalog_store=catalog_store,
    )
    return replace(batch, source="+".join(provenance) if provenance else batch.source)


def _fetch_idx_global_wave_frame(
    client: TushareClient,
    provenance: list[str],
    *,
    reference_store: ReferenceReaderPort,
    target_date: date,
) -> pl.DataFrame:
    with YahooChartClient() as yahoo_client:
        return fetch_index_global_range(
            client=client,
            start_date=target_date - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
            end_date=target_date,
            reference_store=reference_store,
            yahoo_client=yahoo_client,
            provenance_out=provenance,
        )


def _fetch_fx_wave_frame(
    client: TushareClient,
    provenance: list[str],
    *,
    ts_settings: DataSourceSettings,
    reference_store: ReferenceReaderPort,
    target_date: date,
) -> pl.DataFrame:
    with (
        TwelveDataClient(api_key=ts_settings.twelvedata_api_key) as td_client,
        YahooChartClient() as yahoo_client,
    ):
        return fetch_fx_bar_daily_range(
            client=client,
            reference_store=reference_store,
            start_date=target_date - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
            end_date=target_date,
            options=CrossMarketFetchOptions(
                twelvedata_client=td_client,
                yahoo_client=yahoo_client,
                provenance_out=provenance,
            ),
        )


def _fetch_commodity_spot_wave_frame(
    client: TushareClient,
    provenance: list[str],
    *,
    ts_settings: DataSourceSettings,
    reference_store: ReferenceReaderPort,
    target_date: date,
) -> pl.DataFrame:
    with TwelveDataClient(api_key=ts_settings.twelvedata_api_key) as td_client:
        return fetch_commodity_spot_bar_daily_range(
            client=client,
            reference_store=reference_store,
            start_date=target_date - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
            end_date=target_date,
            options=CrossMarketFetchOptions(
                twelvedata_client=td_client,
                include_sge=True,
                provenance_out=provenance,
            ),
        )


def _build_cross_market_tushare_wave_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    ts_settings: DataSourceSettings,
    lake_reader: LakePartitionReader | None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    def _fut_cn_batch(target_date: date) -> WaveFetchBatch:
        prior_cn_dom = _load_prior_cn_futures_dominant_contracts(
            lake_reader, before_date=target_date
        )
        return _run_tushare_wave_batch(
            ts_settings=ts_settings,
            dataset_key="fut_cn_bar_daily",
            fn=lambda c: fetch_fut_cn_bar_daily_range(
                client=c,
                start_date=target_date,
                end_date=target_date,
                reference_store=reference_store,
                prior_dominant_contracts=prior_cn_dom,
            ),
            partition_key=str(target_date.year),
            source="tushare",
            catalog_store=catalog_store,
        )

    def _basis_batch(target_date: date) -> WaveFetchBatch:
        prior_dom = _load_prior_dominant_contracts(
            lake_reader, before_date=target_date, reference_store=reference_store
        )
        persisted_fut_cn = _load_persisted_cn_futures_range(
            lake_reader, start_date=target_date, end_date=target_date
        )

        def _fetch(client: TushareClient) -> pl.DataFrame:
            spot = fetch_index_daily_range(
                client=client,
                start_date=target_date,
                end_date=target_date,
                reference_store=reference_store,
            )
            if persisted_fut_cn is not None and not persisted_fut_cn.is_empty():
                return derive_index_futures_basis_from_cn_bars(
                    settings=ts_settings,
                    client=client,
                    fut_cn_bars=persisted_fut_cn,
                    spot_index_daily=spot,
                    reference_store=reference_store,
                    prior_dominant_contracts=prior_dom,
                )
            return _call_fetch_index_futures_basis(
                settings=ts_settings,
                client=client,
                start_date=target_date,
                end_date=target_date,
                spot_index_daily=spot,
                reference_store=reference_store,
                prior_dominant_contracts=prior_dom,
            )

        return _run_tushare_wave_batch(
            ts_settings=ts_settings,
            dataset_key="fut_index_basis_daily",
            fn=_fetch,
            partition_key="all",
            source="tushare",
            catalog_store=catalog_store,
        )

    return {
        "fut_cn_bar_daily": _fut_cn_batch,
        "fut_index_basis_daily": _basis_batch,
        "idx_global_bar_daily": lambda d: _run_cross_wave_with_provenance(
            ts_settings=ts_settings,
            catalog_store=catalog_store,
            dataset_key="idx_global_bar_daily",
            partition_key=str(d.year),
            default_source="tushare",
            fn=lambda c, p: _fetch_idx_global_wave_frame(
                c, p, reference_store=reference_store, target_date=d
            ),
        ),
        "fx_bar_daily": lambda d: _run_cross_wave_with_provenance(
            ts_settings=ts_settings,
            catalog_store=catalog_store,
            dataset_key="fx_bar_daily",
            partition_key=str(d.year),
            default_source="tushare_fxcm",
            fn=lambda c, p: _fetch_fx_wave_frame(
                c,
                p,
                ts_settings=ts_settings,
                reference_store=reference_store,
                target_date=d,
            ),
        ),
        "commodity_spot_bar_daily": lambda d: _run_cross_wave_with_provenance(
            ts_settings=ts_settings,
            catalog_store=catalog_store,
            dataset_key="commodity_spot_bar_daily",
            partition_key=str(d.year),
            default_source="tushare_fxcm",
            fn=lambda c, p: _fetch_commodity_spot_wave_frame(
                c,
                p,
                ts_settings=ts_settings,
                reference_store=reference_store,
                target_date=d,
            ),
        ),
    }


def _build_tushare_wave_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    ts_settings: DataSourceSettings,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    eltdx_emergency_adapter: object | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    def _run_batch(
        dataset_key: str,
        fn: Callable[[TushareClient], pl.DataFrame],
        *,
        partition_key: str,
        source: str = "tushare",
    ) -> WaveFetchBatch:
        return _run_tushare_wave_batch(
            ts_settings=ts_settings,
            dataset_key=dataset_key,
            fn=fn,
            partition_key=partition_key,
            source=source,
            catalog_store=catalog_store,
        )

    _equity_daily_batch, _etf_daily_batch, _index_daily_batch = (
        _build_c0_daily_handlers(
            _C0EmergencyContext(
                ts_settings=ts_settings,
                fallback_guard=fallback_guard,
                reference_store=reference_store,
                catalog_store=catalog_store,
                lake_reader=lake_reader,
                eltdx_emergency_adapter=eltdx_emergency_adapter,
            ),
            _run_batch,
        )
    )
    cross_handlers = _build_cross_market_tushare_wave_handlers(
        reference_store=reference_store,
        catalog_store=catalog_store,
        ts_settings=ts_settings,
        lake_reader=lake_reader,
    )

    def _ref_dividend_batch(target_date: date) -> WaveFetchBatch:
        return _ref_dividend_batch_for(
            reference_store=reference_store,
            catalog_store=catalog_store,
            ts_settings=ts_settings,
            target_date=target_date,
        )

    def _pledge_weekly_batch(target_date: date) -> WaveFetchBatch:
        return _pledge_weekly_batch_for(
            reference_store=reference_store,
            catalog_store=catalog_store,
            ts_settings=ts_settings,
            target_date=target_date,
        )

    return {
        "eq_bar_daily": _equity_daily_batch,
        "eq_valuation_daily": lambda d: _run_batch(
            "eq_valuation_daily",
            lambda c: fetch_equity_daily_basic_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
                lake_reader=lake_reader,
            ),
            partition_key=str(d.year),
        ),
        "eq_moneyflow_daily": lambda d: _run_batch(
            "eq_moneyflow_daily",
            lambda c: fetch_equity_moneyflow_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        "eq_chip_distribution_daily": lambda d: _run_batch(
            "eq_chip_distribution_daily",
            lambda c: fetch_equity_cyq_perf_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        "fin_statement_vintages": lambda d: _run_batch(
            "fin_statement_vintages",
            lambda c: fetch_equity_financial_raw_window(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_FINANCIAL_WAVE_LOOKBACK_DAYS),
                end_date=d,
                lake_reader=lake_reader,
            ),
            partition_key=str(d.year),
        ),
        "fin_metric_vintages": lambda d: _run_batch(
            "fin_metric_vintages",
            lambda c: fetch_equity_financial_ttm_incremental(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=d,
                lake_reader=lake_reader,
                options=TtmIncrementalOptions(
                    lookback_days=_FINANCIAL_WAVE_LOOKBACK_DAYS
                ),
            ),
            partition_key="all",
        ),
        "fin_earnings_events": lambda d: _run_batch(
            "fin_earnings_events",
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "etf_bar_daily": _etf_daily_batch,
        "etf_nav_daily": lambda d: replace(
            _run_batch(
                "etf_nav_daily",
                lambda c: fetch_etf_nav_daily_dates(
                    client=c,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    trade_dates=_recent_sessions_inclusive(
                        reference_store, d, _ETF_WAVE4_REREAD_SESSIONS
                    ),
                    lake_reader=lake_reader,
                    coalesce_existing=True,
                ),
                partition_key=str(d.year),
            ),
            coalesce_columns=ETF_NAV_COALESCE_COLUMNS,
        ),
        "etf_dividend_events": lambda d: _run_batch(
            "etf_dividend_events",
            lambda c: fetch_etf_dividend_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_ETF_DIVIDEND_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "idx_bar_daily": _index_daily_batch,
        "idx_constituent_weight_monthly": lambda d: _run_batch(
            "idx_constituent_weight_monthly",
            lambda c: fetch_index_weights_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_INDEX_WEIGHTS_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key=str(d.year),
        ),
        "idx_valuation_daily": lambda d: _run_batch(
            "idx_valuation_daily",
            lambda c: fetch_index_valuation_range(
                client=c,
                start_date=d,
                end_date=d,
                include_sw_daily=True,
                reference_store=reference_store,
            ),
            partition_key=str(d.year),
        ),
        **cross_handlers,
        "eq_limit_hit_daily": lambda d: _run_batch(
            "eq_limit_hit_daily",
            lambda c: fetch_smart_limit_list_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        "eq_dragon_tiger_seat_daily": lambda d: _run_batch(
            "eq_dragon_tiger_seat_daily",
            lambda c: fetch_smart_top_list_inst_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
            ),
            partition_key=str(d.year),
        ),
        "eq_margin_daily": lambda d: replace(
            _run_batch(
                "eq_margin_daily",
                lambda c: fetch_eq_margin_daily_dates(
                    client=c,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    trade_dates=_previous_sessions(
                        reference_store, d, _MARGIN_REREAD_SESSIONS
                    ),
                ),
                partition_key=str(d.year),
            ),
            coalesce_columns=_EQ_MARGIN_COALESCE_COLUMNS,
        ),
        "ref_margin_eligibility_intervals": lambda d: _run_batch(
            "ref_margin_eligibility_intervals",
            lambda c: fetch_ref_margin_eligibility_intervals(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_previous_sessions(
                    reference_store, d, _MARGIN_REREAD_SESSIONS
                ),
                existing_active_ids=_load_open_interval_ids(
                    lake_reader,
                    "ref_margin_eligibility_intervals",
                    flag_col="is_margin_buy_eligible",
                ),
            ),
            partition_key="all",
        ),
        "ref_security_status_intervals": lambda d: _run_batch(
            "ref_security_status_intervals",
            lambda c: fetch_ref_security_status_intervals(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=(d,),
                existing_st_ids=_load_open_interval_ids(
                    lake_reader,
                    "ref_security_status_intervals",
                    flag_col="is_st",
                ),
            ),
            partition_key="all",
        ),
        "corp_equity_pledge_weekly": _pledge_weekly_batch,
        "corp_share_unlock_events": lambda d: _run_batch(
            "corp_share_unlock_events",
            lambda c: fetch_smart_share_float_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
                options=ShareFloatFetchOptions(by_ann_date=True),
            ),
            partition_key="all",
        ),
        "corp_repurchase_events": lambda d: _run_batch(
            "corp_repurchase_events",
            lambda c: fetch_smart_repurchase_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "idx_sector_moneyflow_daily": lambda d: _run_batch(
            "idx_sector_moneyflow_daily",
            lambda c: fetch_smart_industry_flow_day(
                settings=ts_settings,
                client=c,
                target_date=d,
                reference_store=reference_store,
            ),
            partition_key=str(d.year),
            source="tushare_ths",
        ),
        "corp_holder_count_events": lambda d: _run_batch(
            "corp_holder_count_events",
            lambda c: fetch_smart_holder_window(
                settings=ts_settings,
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=d,
                kind="number",
                lookback_days=_holder_number_lookback_days(catalog_store, d),
            ),
            partition_key="all",
        ),
        "corp_insider_trade_events": lambda d: _run_batch(
            "corp_insider_trade_events",
            lambda c: fetch_smart_holder_window(
                settings=ts_settings,
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=d,
                kind="trade",
            ),
            partition_key="all",
        ),
        "corp_dividend_events": _ref_dividend_batch,
        "ref_industry_intervals": lambda _d: _run_batch(
            "ref_industry_intervals",
            lambda c: fetch_ref_industry_member(
                client=c, reference_store=reference_store, catalog_store=catalog_store
            ),
            partition_key="all",
        ),
    }


def _load_cn_bond_prior_frame(
    lake_reader: LakePartitionReader | None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame | None:
    if lake_reader is None or "all" not in lake_reader.list_partitions(
        "rate_cn_yield_daily"
    ):
        return None
    loaded = lake_reader.read_partition("rate_cn_yield_daily", "all")
    if loaded.is_empty():
        return None
    if reference_store is None or "instrument_id" not in loaded.columns:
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


def _prev_or_same_open_date(
    reference_store: ReferenceReaderPort | None,
    target_date: date,
) -> date:
    """Clamp non-trading target dates (e.g. Saturday weekly wave) to last open day."""
    if reference_store is None:
        return target_date
    open_days = reference_store.list_trading_days(
        target_date - timedelta(days=20), target_date
    )
    return open_days[-1] if open_days else target_date


def _count_consecutive_bond_carry_days(
    prior_frame: pl.DataFrame | None,
    *,
    before_date: date,
) -> int:
    """Count trailing consecutive carried-forward days for ``CN_BOND_YIELD_10Y``."""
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
    # Pure fact table rate_cn_yield_daily has no source/flag columns: count
    # trailing consecutive days whose 10Y yield is bit-for-bit identical to the
    # preceding trading day (carry-forward copies the previous day's yield verbatim).
    if "value" not in ten_y.columns:
        return 0
    values = [v for v in ten_y.get_column("value").to_list() if v is not None]
    for idx in range(len(values) - 1):
        if float(values[idx]) == float(values[idx + 1]):
            count += 1
        else:
            break
    return count


def _build_cn_rate_wave_handler(
    *,
    cn_bond_provider: CnBondYieldProvider,
    lake_reader: LakePartitionReader | None,
    reference_store: ReferenceReaderPort | None = None,
    allow_empty_lake_skip: bool = True,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_cn_rate_day(target_date: date) -> WaveFetchBatch:
        effective_target = _prev_or_same_open_date(reference_store, target_date)
        prior_frame = _load_cn_bond_prior_frame(lake_reader, reference_store)
        consecutive_carry_days = _count_consecutive_bond_carry_days(
            prior_frame, before_date=effective_target
        )
        fetch_params = inspect.signature(cn_bond_provider.fetch).parameters
        has_carry_param = "carry_forward_days_used" in fetch_params
        try:
            if prior_frame is not None and has_carry_param:
                result = cn_bond_provider.fetch(
                    start_date=effective_target,
                    end_date=effective_target,
                    prior_frame=prior_frame,
                    carry_forward_days_used=consecutive_carry_days,
                )
            elif prior_frame is not None:
                result = cn_bond_provider.fetch(
                    start_date=effective_target,
                    end_date=effective_target,
                    prior_frame=prior_frame,
                )
            elif has_carry_param:
                result = cn_bond_provider.fetch(
                    start_date=effective_target,
                    end_date=effective_target,
                    carry_forward_days_used=consecutive_carry_days,
                )
            else:
                result = cn_bond_provider.fetch(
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
            result.frame, reference_store=reference_store
        )
        return WaveFetchBatch(
            frame=shaped,
            partition_key="all",
            source=result.provider_used,
            degraded_reason=result.degraded_reason,
        )

    return _fetch_cn_rate_day


def _build_cn_macro_wave_handler(
    *,
    source_settings: DataSourceSettings | None,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_cn_macro_day(target_date: date) -> WaveFetchBatch:
        if source_settings is None or not source_settings.tushare_token:
            return WaveFetchBatch(
                frame=empty_lake_frame("macro_cn_indicator_vintages"),
                partition_key="all",
                source="tushare",
                degraded_reason="tushare_token_unconfigured",
                optional_skip=True,
            )
        effective_target = _prev_or_same_open_date(reference_store, target_date)
        with _borrow_tushare_client(source_settings) as client:
            lookback_start = effective_target - timedelta(
                days=_CN_MACRO_WAVE_LOOKBACK_DAYS
            )
            frame = fetch_cn_macro_series_range(
                client=client,
                start_date=lookback_start,
                end_date=effective_target,
                catalog_store=catalog_store,
                reference_store=reference_store,
            )
        return WaveFetchBatch(
            frame=frame,
            partition_key="all",
            source="tushare",
        )

    return _fetch_cn_macro_day


def build_lake_wave3_handlers(
    *,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 3 strict overrides (CN macro + 3d ETF NAV coalesce re-read)."""
    handlers: dict[str, Callable[[date], WaveFetchBatch]] = {
        "rate_cn_yield_daily": _build_cn_rate_wave_handler(
            cn_bond_provider=cn_bond_provider,
            lake_reader=lake_reader,
            reference_store=reference_store,
            allow_empty_lake_skip=False,
        ),
        "macro_cn_indicator_vintages": _build_cn_macro_wave_handler(
            source_settings=source_settings,
            reference_store=reference_store,
            catalog_store=catalog_store,
        ),
    }
    if (
        source_settings is not None
        and source_settings.tushare_token
        and reference_store is not None
    ):
        ts_settings = source_settings
        ref_store = reference_store
        cat_store = catalog_store

        def _etf_nav_wave3_batch(target_date: date) -> WaveFetchBatch:
            sessions = _recent_sessions_inclusive(
                ref_store, target_date, _ETF_WAVE4_REREAD_SESSIONS
            )
            with (
                _field_omission_context(
                    cat_store, dataset_key="etf_nav_daily", trade_date=target_date
                ),
                _borrow_tushare_client(ts_settings) as client,
            ):
                frame = fetch_etf_nav_daily_dates(
                    client=client,
                    reference_store=ref_store,
                    catalog_store=cat_store,
                    trade_dates=sessions,
                    lake_reader=lake_reader,
                    coalesce_existing=True,
                )
            partition_year = (
                str(sessions[-1].year) if sessions else str(target_date.year)
            )
            return WaveFetchBatch(
                frame=frame,
                partition_key=partition_year,
                source="tushare",
                coalesce_columns=ETF_NAV_COALESCE_COLUMNS,
            )

        handlers["etf_nav_daily"] = _etf_nav_wave3_batch
    return handlers


def _load_open_interval_ids(
    lake_reader: LakePartitionReader | None,
    dataset_key: str,
    *,
    flag_col: str,
) -> set[int]:
    if lake_reader is None or "all" not in lake_reader.list_partitions(dataset_key):
        return set()
    frame = lake_reader.read_partition(dataset_key, "all")
    if frame.is_empty() or not {"instrument_id", "effective_to", flag_col}.issubset(
        frame.columns
    ):
        return set()
    active = frame.filter(
        (pl.col("effective_to") == date(9999, 12, 31))
        & pl.col(flag_col).fill_null(False)
    )
    return {int(v) for v in active.get_column("instrument_id").drop_nulls().to_list()}


def _build_fred_wave_handlers(
    fred_key: str,
    *,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> tuple[Callable[[date], WaveFetchBatch], Callable[[date], WaveFetchBatch]]:
    cached_sync: dict[date, tuple[pl.DataFrame, pl.DataFrame]] = {}

    def _sync_raw(target_date: date) -> tuple[pl.DataFrame, pl.DataFrame]:
        if target_date in cached_sync:
            return cached_sync[target_date]
        existing: pl.DataFrame | None = None
        if lake_reader is not None and "all" in lake_reader.list_partitions(
            "macro_us_indicator_vintages"
        ):
            loaded = lake_reader.read_partition("macro_us_indicator_vintages", "all")
            if not loaded.is_empty():
                existing = loaded
        last_sync: date | None = None
        if catalog_store is not None:
            sync_dates = [
                wm.latest_business_date
                for key in ("macro_us_indicator_vintages", "rate_us_yield_daily")
                if (wm := catalog_store.get_watermark(key)) is not None
                and wm.latest_business_date is not None
            ]
            if sync_dates:
                last_sync = min(sync_dates)
        adapter = MacroFredAdapter(api_key=fred_key)
        with adapter:
            raw = adapter.sync_alfred_incremental(
                list(FRED_INDICATORS),
                target_date=target_date,
                existing_frame=existing,
                last_sync_date=last_sync,
            )
        result = split_us_macro_and_rate_yields(raw, reference_store=reference_store)
        cached_sync.clear()
        cached_sync[target_date] = result
        return result

    def _fetch_us_macro(target_date: date) -> WaveFetchBatch:
        macro_df, _ = _sync_raw(target_date)
        return WaveFetchBatch(
            frame=macro_df,
            partition_key="all",
            source="fred_alfred",
            merge_existing=True,
        )

    def _fetch_us_rates(target_date: date) -> WaveFetchBatch:
        _, rate_df = _sync_raw(target_date)
        return WaveFetchBatch(
            frame=rate_df,
            partition_key="all",
            source="fred_alfred",
            merge_existing=True,
        )

    return _fetch_us_macro, _fetch_us_rates


def _build_crypto_wave_handler(
    *,
    reference_store: ReferenceReaderPort,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_crypto_day(target_date: date) -> WaveFetchBatch:
        end_d = target_date - timedelta(days=1)
        start_d = end_d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS)
        with BinanceVisionClient() as client:
            frame = fetch_crypto_bar_daily_range(
                start_date=start_d,
                end_date=end_d,
                reference_store=reference_store,
                client=client,
            )
        return WaveFetchBatch(
            frame=frame,
            partition_key=str(end_d.year),
            source="binance_vision",
            optional_skip=frame.is_empty(),
        )

    return _fetch_crypto_day


def _build_fut_global_wave_handler(
    *,
    reference_store: ReferenceReaderPort,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_fut_global_day(target_date: date) -> WaveFetchBatch:
        end_d = target_date - timedelta(days=1)
        start_d = end_d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS)
        with YahooChartClient() as yahoo_client:
            frame = fetch_fut_global_bar_daily_range(
                start_date=start_d,
                end_date=end_d,
                reference_store=reference_store,
                yahoo_client=yahoo_client,
            )
        return WaveFetchBatch(
            frame=frame,
            partition_key=str(end_d.year),
            source="yahoo_chart",
            optional_skip=frame.is_empty(),
        )

    return _fetch_fut_global_day


def build_lake_wave_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    eltdx_emergency_adapter: object | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Data Layer v2 dataset fetch handlers from configured upstream sources."""
    handlers: dict[str, Callable[[date], WaveFetchBatch]] = {
        "rate_cn_yield_daily": _build_cn_rate_wave_handler(
            cn_bond_provider=cn_bond_provider,
            lake_reader=lake_reader,
            reference_store=reference_store,
        ),
        "macro_cn_indicator_vintages": _build_cn_macro_wave_handler(
            source_settings=source_settings,
            reference_store=reference_store,
            catalog_store=catalog_store,
        ),
        "crypto_bar_daily": _build_crypto_wave_handler(
            reference_store=reference_store,
        ),
        "fut_global_bar_daily": _build_fut_global_wave_handler(
            reference_store=reference_store,
        ),
    }

    if source_settings is not None:
        if source_settings.fred_api_key:
            us_macro_fn, us_rate_fn = _build_fred_wave_handlers(
                source_settings.fred_api_key,
                reference_store=reference_store,
                catalog_store=catalog_store,
                lake_reader=lake_reader,
            )
            handlers["macro_us_indicator_vintages"] = us_macro_fn
            handlers["rate_us_yield_daily"] = us_rate_fn
        elif source_settings.tushare_token:
            handlers["macro_us_indicator_vintages"] = lambda _d: WaveFetchBatch(
                frame=empty_lake_frame("macro_us_indicator_vintages"),
                partition_key="all",
                source="fred_alfred",
                degraded_reason="fred_api_key_unconfigured",
                optional_skip=True,
            )
            handlers["rate_us_yield_daily"] = lambda _d: WaveFetchBatch(
                frame=empty_lake_frame("rate_us_yield_daily"),
                partition_key="all",
                source="fred_alfred",
                degraded_reason="fred_api_key_unconfigured",
                optional_skip=True,
            )

        if source_settings.tushare_token:
            handlers.update(
                _build_tushare_wave_handlers(
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    ts_settings=source_settings,
                    lake_reader=lake_reader,
                    fallback_guard=fallback_guard,
                    eltdx_emergency_adapter=eltdx_emergency_adapter,
                )
            )
        elif fallback_guard is not None and (
            source_settings.fuyao_api_key or eltdx_emergency_adapter is not None
        ):
            emg_ctx = _C0EmergencyContext(
                ts_settings=source_settings,
                fallback_guard=fallback_guard,
                reference_store=reference_store,
                catalog_store=catalog_store,
                lake_reader=lake_reader,
                eltdx_emergency_adapter=eltdx_emergency_adapter,
            )
            handlers["eq_bar_daily"] = lambda d: _fetch_c0_fallback_batch(
                emg_ctx,
                dataset_key="eq_bar_daily",
                target_date=d,
                fuyao_fetch_fn=lambda src: fetch_equity_daily_fuyao(
                    fuyao_source=src,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    target_date=d,
                ),
            )
            handlers["idx_bar_daily"] = lambda d: _fetch_c0_fallback_batch(
                emg_ctx,
                dataset_key="idx_bar_daily",
                target_date=d,
                fuyao_fetch_fn=lambda src: fetch_index_daily_fuyao(
                    fuyao_source=src,
                    target_date=d,
                    reference_store=reference_store,
                ),
            )
            if eltdx_emergency_adapter is not None:
                handlers["etf_bar_daily"] = lambda d: fetch_c0_bars_eltdx_emergency(
                    dataset_key="etf_bar_daily",
                    eltdx_adapter=eltdx_emergency_adapter,
                    reference_store=reference_store,
                    target_date=d,
                    fallback_guard=fallback_guard,
                    lake_reader=lake_reader,
                )

    return handlers


_EQ_MARGIN_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "margin_buy_balance",
    "margin_buy_amount",
    "margin_repay_amount",
    "short_sell_balance",
    "short_sell_volume",
    "short_sell_balance_shares",
    "total_margin_short_balance",
)


def build_lake_wave4_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 4 pre-open multi-session re-read overrides."""
    if source_settings is None or not source_settings.tushare_token:
        return {}

    def _etf_nav_wave4_batch(target_date: date) -> WaveFetchBatch:
        sessions = _previous_sessions(
            reference_store, target_date, _ETF_WAVE4_REREAD_SESSIONS
        )
        with (
            _field_omission_context(
                catalog_store, dataset_key="etf_nav_daily", trade_date=target_date
            ),
            _borrow_tushare_client(source_settings) as client,
        ):
            frame = fetch_etf_nav_daily_dates(
                client=client,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=sessions,
                lake_reader=lake_reader,
                coalesce_existing=True,
            )
        partition_year = str(sessions[-1].year) if sessions else str(target_date.year)
        return WaveFetchBatch(
            frame=frame,
            partition_key=partition_year,
            source="tushare",
            coalesce_columns=ETF_NAV_COALESCE_COLUMNS,
        )

    def _eq_margin_daily_wave4_batch(target_date: date) -> WaveFetchBatch:
        sessions = _previous_sessions(
            reference_store, target_date, _MARGIN_REREAD_SESSIONS
        )
        batch = _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="eq_margin_daily",
            fn=lambda c: fetch_eq_margin_daily_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=sessions,
            ),
            partition_key=str(target_date.year),
            catalog_store=catalog_store,
            trade_date=target_date,
        )
        return replace(batch, coalesce_columns=_EQ_MARGIN_COALESCE_COLUMNS)

    def _idx_global_wave4_batch(target_date: date) -> WaveFetchBatch:
        start_d = target_date - timedelta(days=7)
        end_d = target_date - timedelta(days=1)
        provenance: list[str] = []

        def _fetch(client: TushareClient) -> pl.DataFrame:
            with YahooChartClient() as yahoo_client:
                return fetch_index_global_range(
                    client=client,
                    start_date=start_d,
                    end_date=end_d,
                    reference_store=reference_store,
                    yahoo_client=yahoo_client,
                    provenance_out=provenance,
                )

        batch = _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="idx_global_bar_daily",
            fn=_fetch,
            partition_key=str(end_d.year),
            catalog_store=catalog_store,
            trade_date=target_date,
        )
        source_label = "+".join(provenance) if provenance else batch.source
        if batch.frame.is_empty():
            return WaveFetchBatch(
                frame=batch.frame,
                partition_key=batch.partition_key,
                source=source_label,
                degraded_reason=batch.degraded_reason,
                optional_skip=True,
            )
        return replace(batch, source=source_label)

    return {
        "etf_nav_daily": _etf_nav_wave4_batch,
        "eq_margin_daily": _eq_margin_daily_wave4_batch,
        "idx_global_bar_daily": _idx_global_wave4_batch,
    }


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


def build_lake_weekly_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Weekly wave overrides (global indices + weekly equity pledge)."""
    if source_settings is None or not source_settings.tushare_token:
        return {}

    def _idx_global_weekly_batch(target_date: date) -> WaveFetchBatch:
        win_start = target_date - timedelta(days=7)
        provenance: list[str] = []

        def _fetch(client: TushareClient) -> pl.DataFrame:
            with YahooChartClient() as yahoo_client:
                return fetch_index_global_range(
                    client=client,
                    start_date=win_start,
                    end_date=target_date,
                    reference_store=reference_store,
                    yahoo_client=yahoo_client,
                    provenance_out=provenance,
                )

        batch = _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="idx_global_bar_daily",
            fn=_fetch,
            partition_key=str(target_date.year),
            catalog_store=catalog_store,
            trade_date=target_date,
        )
        source_label = "+".join(provenance) if provenance else batch.source
        return _finalize_non_trading_index_batch(replace(batch, source=source_label))

    def _pledge_weekly_batch(target_date: date) -> WaveFetchBatch:
        week_days = reference_store.list_trading_days(
            target_date - timedelta(days=10), target_date
        ) or [target_date]
        return _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="corp_equity_pledge_weekly",
            fn=lambda c: fetch_corp_equity_pledge_weekly_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=week_days,
            ),
            partition_key=str(target_date.year),
            catalog_store=catalog_store,
            trade_date=target_date,
        )

    return {
        "idx_global_bar_daily": _idx_global_weekly_batch,
        "corp_equity_pledge_weekly": _pledge_weekly_batch,
    }


def build_lake_monthly_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Monthly wave overrides: 8-period financial rescan & 12-period TTM."""
    if source_settings is None or not source_settings.tushare_token:
        return {}

    def _financial_raw_monthly_batch(target_date: date) -> WaveFetchBatch:
        return _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="fin_statement_vintages",
            fn=lambda c: fetch_equity_financial_raw_recent_periods(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=target_date,
                period_count=8,
                lake_reader=lake_reader,
            ),
            partition_key=str(target_date.year),
            catalog_store=catalog_store,
            trade_date=target_date,
        )

    def _financial_ttm_monthly_batch(target_date: date) -> WaveFetchBatch:
        batch = _run_tushare_wave_batch(
            ts_settings=source_settings,
            dataset_key="fin_metric_vintages",
            fn=lambda c: fetch_equity_financial_ttm_incremental(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=target_date,
                lake_reader=lake_reader,
                options=TtmIncrementalOptions(period_count=12, rebuild_all=True),
            ),
            partition_key="all",
            catalog_store=catalog_store,
            trade_date=target_date,
        )
        return replace(batch, coalesce_columns=_MONTHLY_TTM_FINA_COALESCE_COLUMNS)

    return {
        "fin_statement_vintages": _financial_raw_monthly_batch,
        "fin_metric_vintages": _financial_ttm_monthly_batch,
    }


def refresh_trading_calendar(
    *,
    reference_store: ReferenceStore,
    source_settings: DataSourceSettings,
    target_date: date,
) -> int:
    """Rolling monthly ``trade_cal`` refresh covering ``[year, year + 1]``."""
    if not source_settings.tushare_token:
        return 0
    with _borrow_tushare_client(source_settings) as client:
        df = client.query(
            "trade_cal",
            "cal_date,is_open",
            exchange="SSE",
            start_date=f"{target_date.year}0101",
            end_date=f"{target_date.year + 1}1231",
        )
    rows: list[tuple[date, bool]] = []
    for row in df.iter_rows(named=True):
        cal_day = _parse_yyyymmdd(row.get("cal_date"))
        if cal_day is not None:
            rows.append((cal_day, bool(int(row.get("is_open") or 0))))
    if not rows:
        return 0
    reference_store.upsert_trading_calendar("SSE", rows)
    return len(rows)


@dataclass(frozen=True, slots=True)
class LakeBootstrapFetchers:
    """Data-layer fetcher callbacks powering live Data Layer v2 cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: tuple[str, ...]
    alias_syncer: Callable[[], int] | None = None
    quarterly_dataset_fetcher: Callable[[str, int, int], pl.DataFrame] | None = None


_COMPACT_DATE_LEN = 8
_ISO_DATE_LEN = 10


def _previous_sessions(
    reference_store: ReferenceReaderPort, day: date, count: int
) -> tuple[date, ...]:
    """The ``count`` open sessions before ``day``; raises without a calendar."""
    previous = reference_store.prev_trading_day(day)
    return tuple(
        reference_store.list_trading_days(
            reference_store.offset_trading_days(previous, 1 - count), previous
        )
    )


def _recent_sessions_inclusive(
    reference_store: ReferenceReaderPort, day: date, count: int
) -> tuple[date, ...]:
    """The ``count`` open sessions ending at ``day`` (or last open day <= ``day``)."""
    anchor = _prev_or_same_open_date(reference_store, day)
    try:
        start_day = reference_store.offset_trading_days(anchor, 1 - count)
        days = tuple(reference_store.list_trading_days(start_day, anchor))
        if days:
            return days
    except LookupError:
        pass
    return (anchor,)


def _parse_yyyymmdd(value: object) -> date | None:
    if value is None:
        return None
    raw = str(value).strip()
    if len(raw) == _COMPACT_DATE_LEN and raw.isdigit():
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    if len(raw) == _ISO_DATE_LEN:
        return date.fromisoformat(raw)
    return None


def _exchange_from_ts_code(ts_code: str) -> str:
    suffix = ts_code.rsplit(".", maxsplit=1)[-1].upper()
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE", "CSI": "CSI"}.get(suffix, suffix)


_STOCK_ID_MIN: Final[int] = 1_000_000
_STOCK_ID_START: Final[int] = 1_000_001
_ETF_ID_MIN: Final[int] = 2_000_000
_ETF_ID_START: Final[int] = 2_000_001
_INDEX_ID_MIN: Final[int] = 3_000_000
_INDEX_ID_START: Final[int] = 3_000_001
_INDEX_ID_MAX: Final[int] = 4_000_000


class _BootstrapIdAllocator:
    """Collision-free monotonic ID allocator seeded from existing master rows."""

    def __init__(self, existing: Sequence[InstrumentMasterRow]) -> None:
        self._by_code: dict[str, int] = {r.ts_code: r.instrument_id for r in existing}
        self._used: set[int] = {r.instrument_id for r in existing}
        self._cursors: dict[str, int] = {
            "stock": _next_range_id(
                existing, "stock", _STOCK_ID_MIN, _ETF_ID_MIN, _STOCK_ID_START
            ),
            "etf": _next_range_id(
                existing, "etf", _ETF_ID_MIN, _INDEX_ID_MIN, _ETF_ID_START
            ),
            "index": _next_range_id(
                existing, "index", _INDEX_ID_MIN, _INDEX_ID_MAX, _INDEX_ID_START
            ),
        }

    def allocate(self, asset_class: str, ts_code: str) -> int:
        existing = self._by_code.get(ts_code)
        if existing is not None:
            return existing
        candidate = self._cursors[asset_class]
        while candidate in self._used:
            candidate += 1
        self._used.add(candidate)
        self._by_code[ts_code] = candidate
        self._cursors[asset_class] = candidate + 1
        return candidate


def _next_range_id(
    existing: Sequence[InstrumentMasterRow],
    asset_class: str,
    low: int,
    high: int,
    default_start: int,
) -> int:
    return max(
        (
            r.instrument_id + 1
            for r in existing
            if r.asset_class == asset_class and low <= r.instrument_id < high
        ),
        default=default_start,
    )


def _normalize_etf_basic_frame(raw: pl.DataFrame) -> pl.DataFrame:
    """Normalize ``etf_basic`` columns to ``classify_etf_rules`` expectations."""
    if raw.is_empty():
        return raw
    cols = set(raw.columns)
    name_candidates = [
        pl.col(c).cast(pl.String)
        for c in ("csname", "extname", "name", "cname")
        if c in cols
    ]
    name_expr = (
        pl.coalesce(name_candidates)
        if name_candidates
        else pl.col("ts_code").cast(pl.String)
    )
    status_candidates = [
        pl.col(c).cast(pl.String) for c in ("list_status", "status") if c in cols
    ]
    status_expr = (
        pl.coalesce(status_candidates).fill_null("L")
        if status_candidates
        else pl.lit("L", dtype=pl.String)
    )
    extra_exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String).alias("ts_code"),
        name_expr.alias("name"),
        status_expr.alias("status"),
    ]
    for opt_col in (
        "index_name",
        "index_code",
        "etf_type",
        "exchange",
        "list_date",
        "delist_date",
    ):
        if opt_col in cols:
            extra_exprs.append(pl.col(opt_col).cast(pl.String).alias(opt_col))
        else:
            extra_exprs.append(pl.lit(None, dtype=pl.String).alias(opt_col))
    return raw.select(extra_exprs)


def _enrich_etf_master_catalog(
    etfs: pl.DataFrame,
    *,
    delisted_funds: pl.DataFrame,
    etf_index_meta: pl.DataFrame,
) -> pl.DataFrame:
    """Left-join ``fund_basic(E, D)`` delist_date and ``etf_index`` onto ETFs."""
    enriched = etfs
    if not delisted_funds.is_empty() and {"ts_code", "delist_date"}.issubset(
        delisted_funds.columns
    ):
        fb_delist = (
            delisted_funds.select(
                pl.col("ts_code").cast(pl.String).alias("ts_code"),
                pl.col("delist_date").cast(pl.String).alias("_fb_delist_date"),
            )
            .drop_nulls(subset=["ts_code"])
            .unique(subset=["ts_code"], keep="last")
        )
        enriched = (
            enriched.join(fb_delist, on="ts_code", how="left")
            .with_columns(
                pl.coalesce([pl.col("delist_date"), pl.col("_fb_delist_date")]).alias(
                    "delist_date"
                )
            )
            .drop("_fb_delist_date")
        )
    if not etf_index_meta.is_empty() and "ts_code" in etf_index_meta.columns:
        idx_cols = set(etf_index_meta.columns)
        pub_expr = (
            pl.col("pub_party_name").cast(pl.String).alias("index_publisher")
            if "pub_party_name" in idx_cols
            else pl.lit(None, dtype=pl.String).alias("index_publisher")
        )
        name_cands = [
            pl.col(c).cast(pl.String)
            for c in ("indx_csname", "indx_name")
            if c in idx_cols
        ]
        idx_name_expr = (
            pl.coalesce(name_cands).alias("_idx_meta_name")
            if name_cands
            else pl.lit(None, dtype=pl.String).alias("_idx_meta_name")
        )
        idx_lookup = (
            etf_index_meta.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                pub_expr,
                idx_name_expr,
            )
            .drop_nulls(subset=["index_code"])
            .unique(subset=["index_code"], keep="last")
        )
        enriched = (
            enriched.join(idx_lookup, on="index_code", how="left")
            .with_columns(
                pl.coalesce([pl.col("index_name"), pl.col("_idx_meta_name")]).alias(
                    "index_name"
                )
            )
            .drop("_idx_meta_name")
        )
    elif "index_publisher" not in enriched.columns:
        enriched = enriched.with_columns(
            pl.lit(None, dtype=pl.String).alias("index_publisher")
        )
    return enriched


def _query_bootstrap_catalog_frames(
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Query stock/ETF master catalog tables fail-closed.

    Fetches ``stock_basic`` (L/D/P), ``etf_basic`` (L/D/P), ``fund_basic(E,D)``,
    and ``etf_index``.

    Per ``local-206`` B22, ``local-209`` D3, and ``local-214`` D1.3:
    - ``etf_basic`` lacks ``delist_date``; ``fund_basic(market="E", status="D")``
      backfills true delist dates for delisted ETFs without replacing ``etf_basic``.
    - ``etf_index`` enriches ``index_code`` with official benchmark publisher/name.
    """
    stock_frames: list[pl.DataFrame] = []
    etf_frames: list[pl.DataFrame] = []
    delisted_funds_holder: list[pl.DataFrame] = []
    etf_index_holder: list[pl.DataFrame] = []

    def _run_queries(active_client: TushareClient) -> None:
        for list_status in ("L", "D", "P"):
            part = active_client.query(
                "stock_basic",
                "ts_code,symbol,name,exchange,market,"
                + "list_date,delist_date,list_status",
                list_status=list_status,
            )
            if not part.is_empty():
                stock_frames.append(part)
        for etf_status in ("L", "D", "P"):
            e_part = active_client.query(
                "etf_basic",
                "ts_code,csname,index_code,index_name,exchange,"
                + "list_date,list_status,etf_type",
                list_status=etf_status,
            )
            if not e_part.is_empty():
                etf_frames.append(_normalize_etf_basic_frame(e_part))
        fb_delisted = active_client.query(
            "fund_basic",
            "ts_code,delist_date",
            market="E",
            status="D",
        )
        if not fb_delisted.is_empty():
            delisted_funds_holder.append(fb_delisted)
        idx_meta = active_client.query(
            "etf_index",
            "ts_code,indx_name,indx_csname,pub_party_name",
        )
        if not idx_meta.is_empty():
            etf_index_holder.append(idx_meta)

    if client is not None:
        _run_queries(client)
    else:
        with _make_tushare_client(source_settings) as owned_client:
            _run_queries(owned_client)

    stocks = (
        pl.concat(stock_frames, how="diagonal_relaxed").unique(
            subset=["ts_code"], keep="first"
        )
        if stock_frames
        else pl.DataFrame()
    )
    etfs = (
        pl.concat(etf_frames, how="diagonal_relaxed").unique(
            subset=["ts_code"], keep="first"
        )
        if etf_frames
        else pl.DataFrame()
    )
    if not etfs.is_empty():
        etfs = _enrich_etf_master_catalog(
            etfs,
            delisted_funds=(
                delisted_funds_holder[0] if delisted_funds_holder else pl.DataFrame()
            ),
            etf_index_meta=(
                etf_index_holder[0] if etf_index_holder else pl.DataFrame()
            ),
        )
    return stocks, etfs


def _fetch_bootstrap_instruments(
    reference_store: ReferenceReaderPort,
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None = None,
) -> list[InstrumentMasterRow]:
    rows: list[InstrumentMasterRow] = []
    stocks, funds = _query_bootstrap_catalog_frames(source_settings, client=client)
    allocator = _BootstrapIdAllocator(reference_store.list_instruments())

    for row in stocks.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("stock", ts_code),
                ts_code=ts_code,
                ticker=str(row.get("symbol") or ts_code.split(".", maxsplit=1)[0]),
                name=str(row.get("name") or ts_code),
                asset_class="stock",
                exchange=str(row.get("exchange") or _exchange_from_ts_code(ts_code)),
                board=normalize_cn_equity_board(
                    str(row["market"]) if row.get("market") else None,
                    ts_code,
                ),
                list_date=_parse_yyyymmdd(row.get("list_date")),
                delist_date=_parse_yyyymmdd(row.get("delist_date")),
                is_active=str(row.get("list_status") or "L") == "L",
            )
        )

    _exch_alias = {
        "SH": "SSE",
        "SZ": "SZSE",
        "BJ": "BSE",
        "SSE": "SSE",
        "SZSE": "SZSE",
        "BSE": "BSE",
        "CSI": "CSI",
    }
    etfs = classify_etf_rules(funds) if not funds.is_empty() else pl.DataFrame()
    for row in etfs.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        raw_exch = str(row.get("exchange") or "").strip().upper()
        norm_exch = _exch_alias.get(raw_exch) or _exchange_from_ts_code(ts_code)
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("etf", ts_code),
                ts_code=ts_code,
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=str(row.get("name") or ts_code),
                asset_class="etf",
                exchange=norm_exch,
                list_date=_parse_yyyymmdd(row.get("list_date")),
                delist_date=_parse_yyyymmdd(row.get("delist_date")),
                is_active=str(row.get("status") or "L") == "L",
                etf_category=str(row["etf_category"]),
                settlement_cycle=int(row["settlement_cycle"]),
                price_limit_rate=float(row["price_limit_rate"]),
                nav_lag_days=int(row["nav_lag_days"]),
            )
        )

    for idx_code in CORE_CN_INDICES:
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("index", idx_code),
                ts_code=idx_code,
                ticker=idx_code.split(".", maxsplit=1)[0],
                name=idx_code,
                asset_class="index",
                exchange=_exchange_from_ts_code(idx_code),
                is_active=True,
            )
        )
    return rows


_BSE_ALIAS_FALLBACK_START: Final[date] = date(1990, 1, 1)


def sync_bse_code_aliases(
    *,
    reference_store: ReferenceStore,
    client: TushareClient,
) -> int:
    """
    Sync Tushare ``bse_mapping`` (old 43/83/87 -> 920) into ``instrument_alias``.

    Per ``local-209`` D1, only old codes whose canonical ``n_code`` exists in
    ``instrument_master`` (and where ``o_code`` itself is not already registered
    as a separate transfer/relisted instrument) are persisted as aliases.
    """
    raw = client.query(
        api_name="bse_mapping",
        fields="name,o_code,n_code,list_date",
    )
    if raw.is_empty() or not {"o_code", "n_code"}.issubset(raw.columns):
        return 0
    master_by_code = {
        row.ts_code: row.instrument_id
        for row in reference_store.list_instruments(asset_class="stock")
    }
    synced = 0
    for row in raw.iter_rows(named=True):
        old_code = str(row.get("o_code") or "").strip().upper()
        new_code = str(row.get("n_code") or "").strip().upper()
        if not old_code or not new_code or old_code == new_code:
            continue
        # Keep separate transfer / relisted instruments intact if already in master.
        if old_code in master_by_code:
            continue
        target_iid = master_by_code.get(new_code)
        if target_iid is None:
            continue
        eff_from = _parse_yyyymmdd(row.get("list_date")) or _BSE_ALIAS_FALLBACK_START
        reference_store.upsert_alias(
            instrument_id=target_iid,
            source="tushare",
            alias_code=old_code,
            effective_from=eff_from,
            effective_to=None,
        )
        synced += 1
    return synced


def refresh_instrument_master_and_aliases(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore | None = None,
    source_settings: DataSourceSettings,
) -> tuple[int, int]:
    """
    Refresh security master and BSE code aliases without deleting existing rows.

    Daily trading-day upsert of ``stock_basic``, ``etf_basic``, and
    ``bse_mapping`` (``local-209`` D1/D3).
    """
    if not source_settings.tushare_token:
        return 0, 0
    with (
        _field_omission_context(catalog_store, dataset_key="fut_index_basis_daily"),
        _make_tushare_client(source_settings) as client,
    ):
        rows = _fetch_bootstrap_instruments(
            reference_store, source_settings, client=client
        )
        inst_count = reference_store.upsert_instruments(rows) if rows else 0
        alias_count = sync_bse_code_aliases(
            reference_store=reference_store, client=client
        )
    return inst_count, alias_count


def build_weekly_dividend_reconciler(
    *,
    lake_reader: LakePartitionReader,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    capital_change_fetcher: CapitalChangeFetcherProtocol | None,
) -> Callable[[date], DividendReconciliationReport | None] | None:
    """Build isolated weekly ``eltdx`` dividend reconciler callback (local-208 D6)."""
    if capital_change_fetcher is None:
        return None

    def _reconcile(target_date: date) -> DividendReconciliationReport | None:
        primary = lake_reader.read_dataset("corp_dividend_events")
        if primary.is_empty():
            return None
        stocks = reference_store.list_instruments(asset_class="stock")
        stock_codes = [row.ts_code for row in stocks if row.ts_code]
        if not stock_codes:
            return None
        lifecycles = {
            row.ts_code.strip().upper(): (row.list_date, row.delist_date)
            for row in stocks
            if row.ts_code
        }
        records = capital_change_fetcher.fetch_capital_changes(stock_codes)
        return reconcile_dividends_with_eltdx(
            primary_frame=primary,
            eltdx_records=records,
            catalog_store=catalog_store,
            max_ex_date=target_date,
            instrument_lifecycles=lifecycles,
        )

    return _reconcile


def build_weekly_dual_source_auditor(
    *,
    lake_reader: LakePartitionReader,
    catalog_store: LakeCatalogStore,
    eltdx_adapter: object | None,
    reference_store: ReferenceReaderPort | None = None,
    source_settings: DataSourceSettings | None = None,
    priority_ts_codes_provider: Callable[[], Sequence[str]] | None = None,
) -> (
    Callable[
        [date],
        tuple[AdjResidualAuditReport | None, MarketSampleAuditReport | None],
    ]
    | None
):
    """Build isolated weekly ``eltdx`` dual-source residual + sample auditor."""
    if eltdx_adapter is None:
        return None
    xdxr_adapter = (
        eltdx_adapter if isinstance(eltdx_adapter, EldtxXdxrFetcherProtocol) else None
    )
    bars_adapter = (
        eltdx_adapter if isinstance(eltdx_adapter, EldtxMarketAuditProtocol) else None
    )
    if xdxr_adapter is None and bars_adapter is None:
        return None
    eq_refetch = build_equity_adj_refetcher_for_settings(source_settings)
    etf_refetch = build_etf_adj_refetcher_for_settings(source_settings)

    def _audit(
        target_date: date,
    ) -> tuple[AdjResidualAuditReport | None, MarketSampleAuditReport | None]:
        residual_report: AdjResidualAuditReport | None = None
        sample_report: MarketSampleAuditReport | None = None
        if xdxr_adapter is not None:
            residual_report = audit_adj_factor_residuals_with_eltdx(
                lake_reader=lake_reader,
                catalog_store=catalog_store,
                xdxr_fetcher=xdxr_adapter,
                reference_store=reference_store,
                target_date=target_date,
                refetchers={
                    "eq_bar_daily": eq_refetch,
                    "etf_bar_daily": etf_refetch,
                },
            )
        if bars_adapter is not None:
            priority_codes: Sequence[str] = ()
            if priority_ts_codes_provider is not None:
                try:
                    priority_codes = tuple(priority_ts_codes_provider())
                except (OSError, RuntimeError, ValueError, TypeError) as exc:
                    logger.warning(
                        "Failed to resolve holdings/watchlist priority symbols",
                        event="eltdx_audit_priority_symbols_failed",
                        error=str(exc),
                    )
            sample_report = audit_market_sample_with_eltdx(
                lake_reader=lake_reader,
                catalog_store=catalog_store,
                eltdx_adapter=bars_adapter,
                reference_store=reference_store,
                target_date=target_date,
                priority_ts_codes=priority_codes,
            )
        return residual_report, sample_report

    return _audit


_DEFAULT_BOOTSTRAP_DATASETS: tuple[str, ...] = (
    "idx_bar_daily",
    "idx_global_bar_daily",
    "idx_valuation_daily",
    "fut_cn_bar_daily",
    "fut_global_bar_daily",
    "fut_index_basis_daily",
    "crypto_bar_daily",
    "idx_constituent_weight_monthly",
    "ref_industry_intervals",
    "ref_security_status_intervals",
    "ref_margin_eligibility_intervals",
    "corp_dividend_events",
    "etf_dividend_events",
    "fin_statement_vintages",
    "fin_metric_vintages",
    "fin_earnings_events",
    "eq_bar_daily",
    "eq_valuation_daily",
    "eq_moneyflow_daily",
    "eq_chip_distribution_daily",
    "etf_bar_daily",
    "etf_nav_daily",
    "eq_limit_hit_daily",
    "eq_dragon_tiger_seat_daily",
    "idx_sector_moneyflow_daily",
    "eq_margin_daily",
    "corp_equity_pledge_weekly",
    "corp_share_unlock_events",
    "corp_repurchase_events",
    "corp_holder_count_events",
    "corp_insider_trade_events",
    "rate_cn_yield_daily",
    "macro_cn_indicator_vintages",
    "fx_bar_daily",
    "commodity_spot_bar_daily",
)

CANONICAL_BOOTSTRAP_DATASETS: tuple[str, ...] = (
    *_DEFAULT_BOOTSTRAP_DATASETS,
    "macro_us_indicator_vintages",
    "rate_us_yield_daily",
)


def _fetch_fred_bootstrap_range(
    source_settings: DataSourceSettings,
    full_start: date,
    full_end: date,
) -> pl.DataFrame:
    if not source_settings.fred_api_key:
        return pl.DataFrame()
    adapter = MacroFredAdapter(api_key=source_settings.fred_api_key)
    with adapter:
        return adapter.fetch_alfred_vintages(
            list(FRED_INDICATORS),
            start_date=full_start.isoformat(),
            end_date=full_end.isoformat(),
        )


def _resolve_bootstrap_lake_reader(
    catalog_store: LakeCatalogStore,
    lake_reader: LakePartitionReader | None,
) -> LakePartitionReader | None:
    if lake_reader is not None:
        return lake_reader
    root = catalog_store.state_root
    for candidate in (
        root / "lake",
        root.parent / "lake",
        root.parent / "data" / "lake",
    ):
        if candidate.is_dir():
            return LakePartitionReader(lake_root=candidate)
    return None


def _load_bootstrap_index_spot(
    *,
    client: TushareClient,
    acc_index_by_year: Mapping[int, pl.DataFrame],
    fetched_index_years: set[int],
    expected_years: Sequence[int],
    lake_reader: LakePartitionReader | None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    spot_frames: list[pl.DataFrame] = [
        frame for frame in acc_index_by_year.values() if not frame.is_empty()
    ]
    missing_years = [y for y in expected_years if y not in fetched_index_years]
    uncovered_years: list[int] = []
    available_parts: set[str] = (
        set(lake_reader.list_partitions("idx_bar_daily"))
        if lake_reader is not None
        else set()
    )
    for year in missing_years:
        if lake_reader is not None and str(year) in available_parts:
            part = lake_reader.read_partition("idx_bar_daily", str(year))
            if not part.is_empty():
                spot_frames.append(part)
                continue
        uncovered_years.append(year)
    today = _today()
    for year in uncovered_years:
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), today)
        if y_start <= y_end:
            fetched = fetch_index_daily_range(
                client=client,
                start_date=y_start,
                end_date=y_end,
                reference_store=reference_store,
            )
            if not fetched.is_empty():
                spot_frames.append(fetched)
    if not spot_frames:
        return pl.DataFrame()
    return pl.concat(spot_frames, how="diagonal_relaxed")


def _fetch_share_float_bootstrap(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    full_start: date,
    full_end: date,
) -> pl.DataFrame:
    """
    Bootstrap ``smart_share_float`` including upcoming ``[today+1d, today+365d]``.

    Per ``local-214`` D3: appends future unlock dates already announced on or
    before ``full_end`` (``ann_date <= full_end``) using 30-day bisected chunks.
    """
    hist = fetch_smart_share_float_range(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        start_date=full_start,
        end_date=full_end,
        options=ShareFloatFetchOptions(chunk_days=30, max_ann_date=full_end),
    )
    future_start = full_end + timedelta(days=1)
    future_end = full_end + timedelta(days=365)
    upcoming = fetch_smart_share_float_range(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        start_date=future_start,
        end_date=future_end,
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


def _holder_number_lookback_days(
    catalog_store: LakeCatalogStore, target_date: date
) -> int:
    """Per ``local-214`` D3: ``max(14d, today - last_watermark + 7d)``."""
    wm = catalog_store.get_watermark("corp_holder_count_events")
    if wm is None or wm.latest_business_date is None:
        return 14
    gap = (target_date - wm.latest_business_date).days
    return max(14, gap + 7)


@dataclass(frozen=True, slots=True)
class _IndexBootstrapState:
    acc_index_by_year: Mapping[int, pl.DataFrame]
    fetched_index_years: set[int]
    expected_years: Sequence[int]


@dataclass(frozen=True, slots=True)
class _FinBootstrapState:
    acc_fin_raw_by_year: Mapping[int, pl.DataFrame]
    acc_fina_ind_by_year: Mapping[int, pl.DataFrame]
    fetched_fin_years: set[int]
    expected_years: Sequence[int]


def _fetch_basis_bootstrap(
    *,
    source_settings: DataSourceSettings,
    index_state: _IndexBootstrapState,
    lake_reader: LakePartitionReader | None,
    date_range: tuple[date, date],
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
    fut_cn_by_year: Mapping[int, pl.DataFrame] | None = None,
) -> pl.DataFrame:
    full_start, full_end = date_range
    persisted_fut_cn: pl.DataFrame | None = None
    if fut_cn_by_year:
        non_empty = [f for f in fut_cn_by_year.values() if not f.is_empty()]
        if non_empty:
            persisted_fut_cn = pl.concat(non_empty, how="diagonal_relaxed")
    if persisted_fut_cn is None:
        persisted_fut_cn = _load_persisted_cn_futures_range(
            lake_reader, start_date=full_start, end_date=full_end
        )
    with (
        _field_omission_context(catalog_store, dataset_key="fut_index_basis_daily"),
        _make_tushare_client(source_settings) as client,
    ):
        spot = _load_bootstrap_index_spot(
            client=client,
            acc_index_by_year=index_state.acc_index_by_year,
            fetched_index_years=index_state.fetched_index_years,
            expected_years=index_state.expected_years,
            lake_reader=lake_reader,
            reference_store=reference_store,
        )
        if (
            persisted_fut_cn is not None
            and not persisted_fut_cn.is_empty()
            and reference_store is not None
        ):
            return derive_index_futures_basis_from_cn_bars(
                settings=source_settings,
                client=client,
                fut_cn_bars=persisted_fut_cn,
                spot_index_daily=spot,
                reference_store=reference_store,
            )
        return _call_fetch_index_futures_basis(
            settings=source_settings,
            client=client,
            start_date=full_start,
            end_date=full_end,
            spot_index_daily=spot,
            reference_store=reference_store,
        )


def _fetch_ttm_bootstrap(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings,
    fin_state: _FinBootstrapState,
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    raw_frames: list[pl.DataFrame] = [
        frame
        for frame in fin_state.acc_fin_raw_by_year.values()
        if not frame.is_empty()
    ]
    fina_frames: list[pl.DataFrame] = [
        frame
        for frame in fin_state.acc_fina_ind_by_year.values()
        if not frame.is_empty()
    ]
    missing_years = [
        y for y in fin_state.expected_years if y not in fin_state.fetched_fin_years
    ]
    reloaded_years: list[int] = []
    unfetched_years: list[int] = []
    available_parts = (
        set(lake_reader.list_partitions("fin_statement_vintages"))
        if lake_reader is not None
        else set()
    )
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
            _dataset_tier_context("fin_metric_vintages"),
            _borrow_tushare_client(source_settings) as client,
        ):
            for year in reloaded_years:
                fina_y = fetch_equity_fina_indicator_year(
                    client=client,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    year=year,
                )
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
            for year in unfetched_years:
                raw_y, fina_y = fetch_equity_financial_raw_year(
                    client=client,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    year=year,
                )
                if not raw_y.is_empty():
                    raw_frames.append(raw_y)
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
    return fetch_equity_financial_ttm_from_raw(
        raw_frames=raw_frames,
        fina_frames=fina_frames,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )


def _concat_or_empty(dataset_key: str, frames: list[pl.DataFrame]) -> pl.DataFrame:
    if not frames:
        return empty_lake_frame(dataset_key)
    return pl.concat(frames, how="diagonal_relaxed")


def _open_days_for_bootstrap_year(
    reference_store: ReferenceReaderPort,
    year: int,
    *,
    dataset_key: str | None = None,
) -> list[date]:
    y_start = date(year, 1, 1)
    y_end = min(date(year, 12, 31), _today())
    if dataset_key is not None:
        avail = LAKE_DATASET_SPECS[dataset_key].available_from
        if avail is not None:
            y_start = max(y_start, avail)
    return reference_store.list_trading_days(y_start, y_end) if y_start <= y_end else []


def _clamped_bootstrap_range(
    dataset_key: str,
    start: date,
    end: date,
) -> tuple[date, date] | None:
    avail = LAKE_DATASET_SPECS[dataset_key].available_from
    eff_start = max(start, avail) if avail is not None else start
    return None if eff_start > end else (eff_start, end)


def _make_fred_bootstrap_splitter(
    source_settings: DataSourceSettings,
    reference_store: ReferenceStore,
    full_start: date,
    full_end: date,
) -> Callable[[], tuple[pl.DataFrame, pl.DataFrame]]:
    fred_cache: dict[str, pl.DataFrame] = {}

    def _fetch_fred_split() -> tuple[pl.DataFrame, pl.DataFrame]:
        if "macro" not in fred_cache:
            raw_us = _fetch_fred_bootstrap_range(source_settings, full_start, full_end)
            m_df, r_df = split_us_macro_and_rate_yields(
                raw_us, reference_store=reference_store
            )
            fred_cache["macro"] = m_df
            fred_cache["rate"] = r_df
        return fred_cache["macro"], fred_cache["rate"]

    return _fetch_fred_split


def _bootstrap_year_bounds(
    full_range: tuple[date, date], year: int
) -> tuple[date, date]:
    return max(full_range[0], date(year, 1, 1)), min(full_range[1], date(year, 12, 31))


def _bootstrap_crypto_year(
    reference_store: ReferenceStore,
    full_range: tuple[date, date],
    year: int,
) -> pl.DataFrame:
    y_start, y_end = _bootstrap_year_bounds(full_range, year)
    bounds = _clamped_bootstrap_range("crypto_bar_daily", y_start, y_end)
    if bounds is None:
        return empty_lake_frame("crypto_bar_daily")
    with BinanceVisionClient() as binance_client:
        return fetch_crypto_bar_daily_range(
            start_date=bounds[0],
            end_date=bounds[1],
            reference_store=reference_store,
            client=binance_client,
        )


def _bootstrap_fut_global_year(
    reference_store: ReferenceStore,
    full_range: tuple[date, date],
    year: int,
) -> pl.DataFrame:
    y_start, y_end = _bootstrap_year_bounds(full_range, year)
    if y_end < y_start:
        return empty_lake_frame("fut_global_bar_daily")
    with YahooChartClient() as yahoo_client:
        return fetch_fut_global_bar_daily_range(
            start_date=y_start,
            end_date=y_end,
            reference_store=reference_store,
            yahoo_client=yahoo_client,
        )


def _bootstrap_tushare_cross_year(
    *,
    dataset_key: str,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings,
    year_bounds: tuple[date, date],
) -> pl.DataFrame:
    y_start, y_end = year_bounds
    with (
        _dataset_tier_context(dataset_key),
        _field_omission_context(catalog_store, dataset_key=dataset_key),
        _borrow_tushare_client(source_settings) as client,
    ):
        if dataset_key == "idx_global_bar_daily":
            with YahooChartClient() as yahoo_client:
                return fetch_index_global_range(
                    client=client,
                    start_date=y_start,
                    end_date=y_end,
                    reference_store=reference_store,
                    yahoo_client=yahoo_client,
                )
        if dataset_key == "fx_bar_daily":
            with (
                TwelveDataClient(
                    api_key=source_settings.twelvedata_api_key
                ) as td_client,
                YahooChartClient() as yahoo_client,
            ):
                return fetch_fx_bar_daily_range(
                    client=client,
                    reference_store=reference_store,
                    start_date=y_start,
                    end_date=y_end,
                    options=CrossMarketFetchOptions(
                        twelvedata_client=td_client,
                        yahoo_client=yahoo_client,
                    ),
                )
        with TwelveDataClient(api_key=source_settings.twelvedata_api_key) as td_client:
            return fetch_commodity_spot_bar_daily_range(
                client=client,
                reference_store=reference_store,
                start_date=y_start,
                end_date=y_end,
                options=CrossMarketFetchOptions(
                    twelvedata_client=td_client,
                    include_sge=True,
                ),
            )


def _build_cross_market_bootstrap_dispatch(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings,
    full_range: tuple[date, date],
    lake_reader: LakePartitionReader | None,
    acc_fut_cn_by_year: dict[int, pl.DataFrame],
) -> dict[str, Callable[[int], pl.DataFrame]]:
    def _fetch_fut_cn_year(year: int) -> pl.DataFrame:
        y_start, y_end = _bootstrap_year_bounds(full_range, year)
        reader = _resolve_bootstrap_lake_reader(catalog_store, lake_reader)
        prior_cn_dom = _load_prior_cn_futures_dominant_contracts(
            reader, before_date=y_start
        )
        with (
            _dataset_tier_context("fut_cn_bar_daily"),
            _field_omission_context(catalog_store, dataset_key="fut_cn_bar_daily"),
            _borrow_tushare_client(source_settings) as client,
        ):
            frame = fetch_fut_cn_bar_daily_range(
                client=client,
                start_date=y_start,
                end_date=y_end,
                reference_store=reference_store,
                prior_dominant_contracts=prior_cn_dom,
            )
        if not frame.is_empty():
            acc_fut_cn_by_year[year] = frame
        return frame

    return {
        "fut_cn_bar_daily": _fetch_fut_cn_year,
        "fut_global_bar_daily": lambda y: _bootstrap_fut_global_year(
            reference_store, full_range, y
        ),
        "crypto_bar_daily": lambda y: _bootstrap_crypto_year(
            reference_store, full_range, y
        ),
        "idx_global_bar_daily": lambda y: _bootstrap_tushare_cross_year(
            dataset_key="idx_global_bar_daily",
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=source_settings,
            year_bounds=_bootstrap_year_bounds(full_range, y),
        ),
        "fx_bar_daily": lambda y: _bootstrap_tushare_cross_year(
            dataset_key="fx_bar_daily",
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=source_settings,
            year_bounds=_bootstrap_year_bounds(full_range, y),
        ),
        "commodity_spot_bar_daily": lambda y: _bootstrap_tushare_cross_year(
            dataset_key="commodity_spot_bar_daily",
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=source_settings,
            year_bounds=_bootstrap_year_bounds(full_range, y),
        ),
    }


def _build_bootstrap_dispatch(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings,
    start_year: int,
    end_year: int,
    lake_reader: LakePartitionReader | None = None,
) -> dict[str, Callable[[int], pl.DataFrame]]:
    full_start = date(start_year, 1, 1)
    full_end = min(date(end_year, 12, 31), _today())
    expected_years = tuple(range(start_year, end_year + 1))
    acc_index_by_year: dict[int, pl.DataFrame] = {}
    fetched_index_years: set[int] = set()
    acc_fut_cn_by_year: dict[int, pl.DataFrame] = {}
    acc_fin_raw_by_year: dict[int, pl.DataFrame] = {}
    acc_fina_ind_by_year: dict[int, pl.DataFrame] = {}
    fetched_fin_years: set[int] = set()
    _fetch_fred_split = _make_fred_bootstrap_splitter(
        source_settings, reference_store, full_start, full_end
    )

    def _reader() -> LakePartitionReader | None:
        return _resolve_bootstrap_lake_reader(catalog_store, lake_reader)

    def _open_days(year: int, *, dataset_key: str | None = None) -> list[date]:
        return _open_days_for_bootstrap_year(
            reference_store, year, dataset_key=dataset_key
        )

    def _clamped_range(
        dataset_key: str, start: date, end: date
    ) -> tuple[date, date] | None:
        return _clamped_bootstrap_range(dataset_key, start, end)

    def _ts(
        fn: Callable[[TushareClient], pl.DataFrame],
        *,
        dataset_key: str = "bootstrap",
    ) -> pl.DataFrame:
        with (
            _dataset_tier_context(dataset_key),
            _field_omission_context(catalog_store, dataset_key=dataset_key),
            _borrow_tushare_client(source_settings) as client,
        ):
            return fn(client)

    def _fetch_idx_year(year: int) -> pl.DataFrame:
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), _today())
        frame = _ts(
            lambda c: fetch_index_daily_range(
                client=c,
                start_date=y_start,
                end_date=y_end,
                include_sw_daily=True,
                reference_store=reference_store,
            ),
            dataset_key="idx_bar_daily",
        )
        fetched_index_years.add(year)
        if not frame.is_empty():
            acc_index_by_year[year] = frame
        return frame

    def _fetch_fin_raw(year: int) -> pl.DataFrame:
        with (
            _field_omission_context(
                catalog_store, dataset_key="fin_statement_vintages"
            ),
            _borrow_tushare_client(source_settings) as client,
        ):
            raw_y, fina_y = fetch_equity_financial_raw_year(
                client=client,
                reference_store=reference_store,
                catalog_store=catalog_store,
                year=year,
            )
        fetched_fin_years.add(year)
        if not raw_y.is_empty():
            acc_fin_raw_by_year[year] = raw_y
        if not fina_y.is_empty():
            acc_fina_ind_by_year[year] = fina_y
        return raw_y

    cross_dispatch = _build_cross_market_bootstrap_dispatch(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        full_range=(full_start, full_end),
        lake_reader=lake_reader,
        acc_fut_cn_by_year=acc_fut_cn_by_year,
    )

    return {
        "rate_cn_yield_daily": lambda _y: shape_cn_bond_yield_to_rate_daily(
            cn_bond_provider.fetch(start_date=full_start, end_date=full_end).frame,
            reference_store=reference_store,
        ),
        "macro_cn_indicator_vintages": lambda _y: _ts(
            lambda c: fetch_cn_macro_series_range(
                client=c,
                start_date=full_start,
                end_date=full_end,
                catalog_store=catalog_store,
                reference_store=reference_store,
            ),
            dataset_key="macro_cn_indicator_vintages",
        ),
        "macro_us_indicator_vintages": lambda _y: _fetch_fred_split()[0],
        "rate_us_yield_daily": lambda _y: _fetch_fred_split()[1],
        "idx_bar_daily": _fetch_idx_year,
        "idx_valuation_daily": lambda y: _ts(
            lambda c: fetch_index_valuation_range(
                client=c,
                start_date=max(full_start, date(y, 1, 1)),
                end_date=min(full_end, date(y, 12, 31)),
                include_sw_daily=True,
                reference_store=reference_store,
            ),
            dataset_key="idx_valuation_daily",
        ),
        **cross_dispatch,
        "fut_index_basis_daily": lambda _y: (
            _fetch_basis_bootstrap(
                source_settings=source_settings,
                index_state=_IndexBootstrapState(
                    acc_index_by_year=acc_index_by_year,
                    fetched_index_years=fetched_index_years,
                    expected_years=expected_years,
                ),
                lake_reader=_reader(),
                date_range=bounds,
                reference_store=reference_store,
                fut_cn_by_year=acc_fut_cn_by_year,
            )
            if (bounds := _clamped_range("fut_index_basis_daily", full_start, full_end))
            is not None
            else empty_lake_frame("fut_index_basis_daily")
        ),
        "ref_industry_intervals": lambda _y: _ts(
            lambda c: fetch_ref_industry_member(
                client=c, reference_store=reference_store, catalog_store=catalog_store
            )
        ),
        "ref_security_status_intervals": lambda _y: _ts(
            lambda c: fetch_ref_security_status_intervals(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
            )
        ),
        "ref_margin_eligibility_intervals": lambda _y: _ts(
            lambda c: fetch_ref_margin_eligibility_intervals(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=reference_store.list_trading_days(
                    max(full_start, date(2010, 3, 31)), full_end
                ),
            )
        ),
        "fin_statement_vintages": _fetch_fin_raw,
        "fin_metric_vintages": lambda _y: _fetch_ttm_bootstrap(
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=source_settings,
            fin_state=_FinBootstrapState(
                acc_fin_raw_by_year=acc_fin_raw_by_year,
                acc_fina_ind_by_year=acc_fina_ind_by_year,
                fetched_fin_years=fetched_fin_years,
                expected_years=list(range(max(2007, start_year - 2), end_year + 1)),
            ),
            lake_reader=_reader(),
        ),
        "fin_earnings_events": lambda _y: _ts(
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "eq_bar_daily": lambda y: _ts(
            lambda c: fetch_equity_daily_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "eq_valuation_daily": lambda y: _ts(
            lambda c: fetch_equity_daily_basic_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "eq_moneyflow_daily": lambda y: _ts(
            lambda c: fetch_equity_moneyflow_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="eq_moneyflow_daily"),
            )
        ),
        "etf_bar_daily": lambda y: _ts(
            lambda c: fetch_etf_bar_daily_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "etf_nav_daily": lambda y: _ts(
            lambda c: fetch_etf_nav_daily_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "eq_chip_distribution_daily": lambda y: _ts(
            lambda c: fetch_equity_cyq_perf_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="eq_chip_distribution_daily"),
            )
        ),
        "corp_dividend_events": lambda _y: _ts(
            lambda c: fetch_ref_dividend_history(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "etf_dividend_events": lambda _y: _ts(
            lambda c: fetch_etf_dividend_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "idx_constituent_weight_monthly": lambda y: _ts(
            lambda c: fetch_index_weights_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=max(full_start, date(y, 1, 1)),
                end_date=min(full_end, date(y, 12, 31)),
            )
        ),
        "eq_dragon_tiger_seat_daily": lambda y: _ts(
            lambda c: fetch_smart_top_list_inst_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="eq_dragon_tiger_seat_daily"),
            )
        ),
        "idx_sector_moneyflow_daily": lambda y: _ts(
            lambda c: fetch_smart_industry_flow_dates(
                settings=source_settings,
                client=c,
                trade_dates=_open_days(y, dataset_key="idx_sector_moneyflow_daily"),
                reference_store=reference_store,
            )
        ),
        "corp_holder_count_events": lambda _y: _ts(
            lambda c: fetch_smart_holder_window(
                settings=source_settings,
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=full_end,
                kind="number",
                lookback_days=max(1, (full_end - full_start).days),
            )
        ),
        "corp_insider_trade_events": lambda _y: _ts(
            lambda c: fetch_smart_holder_window(
                settings=source_settings,
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                target_date=full_end,
                kind="trade",
                lookback_days=max(1, (full_end - full_start).days),
            )
        ),
        "eq_limit_hit_daily": lambda y: _ts(
            lambda c: fetch_smart_limit_list_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="eq_limit_hit_daily"),
            )
        ),
        "eq_margin_daily": lambda y: _ts(
            lambda c: fetch_eq_margin_daily_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="eq_margin_daily"),
            )
        ),
        "corp_equity_pledge_weekly": lambda y: _ts(
            lambda c: fetch_corp_equity_pledge_weekly_dates(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                trade_dates=_open_days(y, dataset_key="corp_equity_pledge_weekly"),
            )
        ),
        "corp_share_unlock_events": lambda _y: _ts(
            lambda c: _fetch_share_float_bootstrap(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                full_start=full_start,
                full_end=full_end,
            )
        ),
        "corp_repurchase_events": lambda _y: _ts(
            lambda c: fetch_smart_repurchase_range(
                client=c,
                reference_store=reference_store,
                catalog_store=catalog_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
    }


def _make_quarterly_bootstrap_fetcher(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings,
    lake_reader: LakePartitionReader | None,
    fallback_yearly: Callable[[str, int], pl.DataFrame],
) -> Callable[[str, int, int], pl.DataFrame]:
    def _fetch_quarter(dataset_key: str, year: int, quarter: int) -> pl.DataFrame:
        start_month = (quarter - 1) * 3 + 1
        end_month = quarter * 3
        q_days = [
            d
            for d in _open_days_for_bootstrap_year(
                reference_store, year, dataset_key=dataset_key
            )
            if start_month <= d.month <= end_month
        ]
        if not q_days:
            return empty_lake_frame(dataset_key)
        resolved_reader = _resolve_bootstrap_lake_reader(catalog_store, lake_reader)
        with (
            _dataset_tier_context(dataset_key),
            _field_omission_context(catalog_store, dataset_key=dataset_key),
            _borrow_tushare_client(source_settings) as client,
        ):
            if dataset_key == "eq_bar_daily":
                return fetch_equity_daily_dates(
                    client=client,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    trade_dates=q_days,
                    lake_reader=resolved_reader,
                )
            if dataset_key == "etf_bar_daily":
                return fetch_etf_bar_daily_dates(
                    client=client,
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    trade_dates=q_days,
                    lake_reader=resolved_reader,
                )
        return fallback_yearly(dataset_key, year)

    return _fetch_quarter


def build_lake_bootstrap_fetchers(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings,
    year_range: tuple[int, int],
    dataset_keys: Sequence[str] | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> LakeBootstrapFetchers:
    """Build live bootstrap fetchers for calendar, instruments, and core datasets."""
    start_year, end_year = year_range
    if not source_settings.tushare_token:
        msg = "Live bootstrap requires a configured Tushare token"
        raise ValueError(msg)

    def _fetch_calendar() -> list[tuple[date, bool]]:
        with (
            tushare_criticality_tier("C0"),
            _borrow_tushare_client(source_settings) as client,
        ):
            df = client.query(
                "trade_cal",
                "cal_date,is_open",
                exchange="SSE",
                start_date=f"{start_year}0101",
                end_date=f"{end_year + 1}1231",
            )
        rows: list[tuple[date, bool]] = []
        for row in df.iter_rows(named=True):
            cal_day = _parse_yyyymmdd(row.get("cal_date"))
            if cal_day is not None:
                rows.append((cal_day, bool(int(row.get("is_open") or 0))))
        return rows

    selected_keys: list[str]
    if dataset_keys is not None:
        selected_keys = list(dataset_keys)
    else:
        selected_keys = list(_DEFAULT_BOOTSTRAP_DATASETS)
        if source_settings.fred_api_key:
            selected_keys.append("macro_us_indicator_vintages")
            selected_keys.append("rate_us_yield_daily")

    dispatch = _build_bootstrap_dispatch(
        reference_store=reference_store,
        catalog_store=catalog_store,
        cn_bond_provider=cn_bond_provider,
        source_settings=source_settings,
        start_year=start_year,
        end_year=end_year,
        lake_reader=lake_reader,
    )

    def _fetch_dataset(dataset_key: str, year: int) -> pl.DataFrame:
        fetcher = dispatch.get(dataset_key)
        if fetcher is None:
            return pl.DataFrame()
        with _dataset_tier_context(dataset_key):
            return fetcher(year)

    quarterly_fetcher = _make_quarterly_bootstrap_fetcher(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        lake_reader=lake_reader,
        fallback_yearly=_fetch_dataset,
    )

    def _sync_aliases() -> int:
        seeded = seed_cross_market_instruments(reference_store)
        with (
            tushare_criticality_tier("C0"),
            _borrow_tushare_client(source_settings) as client,
        ):
            bse_count = sync_bse_code_aliases(
                reference_store=reference_store, client=client
            )
        return seeded.aliases_written + bse_count

    return LakeBootstrapFetchers(
        calendar_fetcher=_fetch_calendar,
        instrument_fetcher=lambda: _fetch_bootstrap_instruments(
            reference_store, source_settings
        ),
        yearly_dataset_fetcher=_fetch_dataset,
        dataset_keys=tuple(selected_keys),
        alias_syncer=_sync_aliases,
        quarterly_dataset_fetcher=quarterly_fetcher,
    )


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe using caller-supplied credentials."""
    if not token.strip():
        msg = "Tushare token must be supplied explicitly by caller"
        raise ValueError(msg)
    settings = DataSourceSettings(http_base_url=base_url, tushare_token=token)
    with TushareClient(settings=settings, token=token) as client:
        probe = TushareProxyProbe(
            client,
            base_url=base_url,
            redact_secrets=(token,),
        )
        report: ProxyProbeReport = probe.run(probe_trade_date=probe_date or _today())
    return report.to_dict()
