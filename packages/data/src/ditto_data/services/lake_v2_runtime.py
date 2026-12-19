"""Data-layer runtime helpers for Data Layer v2 CLI, waves, bootstrap, and probe."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import polars as pl

from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError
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
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.dividend_reconciliation import (
    CapitalChangeFetcherProtocol,
    DividendReconciliationReport,
    reconcile_dividends_with_eltdx,
)
from ditto_data.services._lake_v2_extended_fetchers import (
    fetch_cn_macro_series_range,
    fetch_equity_cyq_perf_dates,
    fetch_equity_daily_fuyao,
    fetch_equity_financial_raw_window,
    fetch_equity_financial_ttm_incremental,
    fetch_etf_dividend_range,
    fetch_index_daily_fuyao,
    fetch_index_weights_range,
    fetch_macro_fx_commodity_range,
    fetch_smart_top_list_inst_dates,
)
from ditto_data.services._lake_v2_fetchers import (
    CORE_CN_INDICES,
    fetch_equity_daily_basic_dates,
    fetch_equity_daily_dates,
    fetch_equity_earnings_events_range,
    fetch_equity_fina_indicator_year,
    fetch_equity_financial_raw_year,
    fetch_equity_financial_ttm_from_raw,
    fetch_equity_moneyflow_dates,
    fetch_etf_daily_dates,
    fetch_index_daily_range,
    fetch_index_futures_basis_range,
    fetch_index_valuation_range,
    fetch_ref_dividend_history,
    fetch_ref_dividend_range,
    fetch_ref_industry_member,
    fetch_smart_holder_window,
    fetch_smart_industry_flow_dates,
    fetch_smart_industry_flow_day,
    fetch_smart_limit_list_dates,
    fetch_smart_pledge_margin_dates,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
    ref_dividend_window_start,
)
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldProvider,
    EmptyLakeBondCurveUnavailableError,
)
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.indicators import FRED_INDICATORS
from ditto_data.sources.fuyao.client import FuyaoClient
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import (
    ProxyProbeReport,
    TushareProxyProbe,
    is_permission_denied_error,
)
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")


def _today() -> date:
    """Business ``today`` on the Shanghai wall clock, not the host timezone."""
    return datetime.now(_SHANGHAI_TZ).date()


__all__ = [
    "AUXILIARY_PERMISSION_DATASETS",
    "LakeV2BootstrapFetchers",
    "LakeV2RuntimeBundle",
    "WaveFetchBatch",
    "build_lake_v2_bootstrap_fetchers",
    "build_lake_v2_runtime",
    "build_lake_v2_wave3_handlers",
    "build_lake_v2_wave4_handlers",
    "build_lake_v2_wave_handlers",
    "build_weekly_dividend_reconciler",
    "refresh_instrument_master_and_aliases",
    "run_readonly_proxy_probe",
    "sync_bse_code_aliases",
]

_LOGGER: Final = logging.getLogger(__name__)

AUXILIARY_PERMISSION_DATASETS: Final[frozenset[str]] = frozenset(
    key
    for key, spec in LAKE_DATASET_SPECS.items()
    if spec.auxiliary_permission_degradable
)

_FINANCIAL_WAVE_LOOKBACK_DAYS: Final[int] = 14
_ETF_DIVIDEND_LOOKBACK_DAYS: Final[int] = 14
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


@dataclass(frozen=True, slots=True)
class LakeV2RuntimeBundle:
    """Assembled Tier 1 Parquet + Tier 2 SQLite runtime handles for explicit roots."""

    data_root: Path
    state_root: Path
    lake_root: Path
    control_store: StateControlStore
    partition_reader: LakePartitionReader
    hot_cache: LakeHotCache
    partition_writer: LakePartitionWriter
    query_service: LakeQueryService
    fallback_guard: FuyaoEmergencyFallbackGuard
    cn_bond_provider: CnBondYieldProvider


def build_lake_v2_runtime(
    *,
    data_root: Path,
    state_root: Path,
) -> LakeV2RuntimeBundle:
    """Build Data Layer v2 storage/control services for explicit absolute roots."""
    validated_data, validated_state = validate_explicit_data_roots(
        data_root=data_root,
        state_root=state_root,
    )
    lake_root = validated_data / "lake"
    store = StateControlStore(validated_state)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, control_store=store)
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    query_svc = LakeQueryService(cache=cache, control_store=store)
    fallback = FuyaoEmergencyFallbackGuard(state_root=validated_state / "runtime")
    bond = CnBondYieldProvider(provider_mode="auto")
    return LakeV2RuntimeBundle(
        data_root=validated_data,
        state_root=validated_state,
        lake_root=lake_root,
        control_store=store,
        partition_reader=reader,
        hot_cache=cache,
        partition_writer=writer,
        query_service=query_svc,
        fallback_guard=fallback,
        cn_bond_provider=bond,
    )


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


def _run_tushare_wave_batch(
    *,
    ts_settings: DataSourceSettings,
    dataset_key: str,
    fn: Callable[[TushareClient], pl.DataFrame],
    partition_key: str,
    source: str = "tushare",
) -> WaveFetchBatch:
    try:
        with TushareClient(
            settings=ts_settings, token=ts_settings.tushare_token
        ) as client:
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
    return WaveFetchBatch(frame=frame, partition_key=partition_key, source=source)


def _build_tushare_wave_handlers(
    *,
    control_store: StateControlStore,
    ts_settings: DataSourceSettings,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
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
        )

    def _equity_daily_batch(target_date: date) -> WaveFetchBatch:
        if fallback_guard is not None and fallback_guard.is_enabled():
            return _fetch_fuyao_batch(
                dataset_key="equity_daily",
                source_settings=ts_settings,
                fallback_guard=fallback_guard,
                target_date=target_date,
                fetch_fn=lambda src: fetch_equity_daily_fuyao(
                    fuyao_source=src,
                    control_store=control_store,
                    target_date=target_date,
                ),
                tag_fallback=True,
            )
        return _run_batch(
            "equity_daily",
            lambda c: fetch_equity_daily_dates(
                client=c,
                control_store=control_store,
                trade_dates=(target_date,),
                lake_reader=lake_reader,
            ),
            partition_key=str(target_date.year),
        )

    def _index_daily_batch(target_date: date) -> WaveFetchBatch:
        if fallback_guard is not None and fallback_guard.is_enabled():
            return _fetch_fuyao_batch(
                dataset_key="index_daily",
                source_settings=ts_settings,
                fallback_guard=fallback_guard,
                target_date=target_date,
                fetch_fn=lambda src: fetch_index_daily_fuyao(
                    fuyao_source=src,
                    target_date=target_date,
                ),
            )
        return _run_batch(
            "index_daily",
            lambda c: fetch_index_daily_range(
                client=c, start_date=target_date, end_date=target_date
            ),
            partition_key=str(target_date.year),
        )

    def _basis_batch(target_date: date) -> WaveFetchBatch:
        def _fetch(client: TushareClient) -> pl.DataFrame:
            spot = fetch_index_daily_range(
                client=client, start_date=target_date, end_date=target_date
            )
            return fetch_index_futures_basis_range(
                settings=ts_settings,
                client=client,
                start_date=target_date,
                end_date=target_date,
                spot_index_daily=spot,
            )

        return _run_batch("index_futures_basis", _fetch, partition_key="all")

    def _ref_dividend_batch(target_date: date) -> WaveFetchBatch:
        win_start = ref_dividend_window_start(control_store, target_date)
        batch = _run_batch(
            "ref_dividend",
            lambda c: fetch_ref_dividend_range(
                client=c,
                control_store=control_store,
                target_date=target_date,
                since=win_start,
            ),
            partition_key="all",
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

    return {
        "equity_daily": _equity_daily_batch,
        "equity_daily_basic": lambda d: _run_batch(
            "equity_daily_basic",
            lambda c: fetch_equity_daily_basic_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_moneyflow": lambda d: _run_batch(
            "equity_moneyflow",
            lambda c: fetch_equity_moneyflow_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_cyq_perf": lambda d: _run_batch(
            "equity_cyq_perf",
            lambda c: fetch_equity_cyq_perf_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_financial_raw": lambda d: _run_batch(
            "equity_financial_raw",
            lambda c: fetch_equity_financial_raw_window(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_FINANCIAL_WAVE_LOOKBACK_DAYS),
                end_date=d,
                lake_reader=lake_reader,
            ),
            partition_key=str(d.year),
        ),
        "equity_financial_ttm": lambda d: _run_batch(
            "equity_financial_ttm",
            lambda c: fetch_equity_financial_ttm_incremental(
                client=c,
                control_store=control_store,
                target_date=d,
                lake_reader=lake_reader,
                lookback_days=_FINANCIAL_WAVE_LOOKBACK_DAYS,
            ),
            partition_key="all",
        ),
        "equity_earnings_events": lambda d: _run_batch(
            "equity_earnings_events",
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "etf_daily": lambda d: _run_batch(
            "etf_daily",
            lambda c: fetch_etf_daily_dates(
                client=c,
                control_store=control_store,
                trade_dates=(d,),
                lake_reader=lake_reader,
            ),
            partition_key=str(d.year),
        ),
        "etf_dividend": lambda d: _run_batch(
            "etf_dividend",
            lambda c: fetch_etf_dividend_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_ETF_DIVIDEND_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "index_daily": _index_daily_batch,
        "index_weights": lambda d: _run_batch(
            "index_weights",
            lambda c: fetch_index_weights_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_INDEX_WEIGHTS_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key=str(d.year),
        ),
        "index_valuation": lambda d: _run_batch(
            "index_valuation",
            lambda c: fetch_index_valuation_range(client=c, start_date=d, end_date=d),
            partition_key="all",
        ),
        "index_futures_basis": _basis_batch,
        "macro_fx_commodity": lambda d: _run_batch(
            "macro_fx_commodity",
            lambda c: fetch_macro_fx_commodity_range(
                client=c,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
            source="tushare_fxcm",
        ),
        "smart_limit_list": lambda d: _run_batch(
            "smart_limit_list",
            lambda c: fetch_smart_limit_list_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "smart_top_list_inst": lambda d: _run_batch(
            "smart_top_list_inst",
            lambda c: fetch_smart_top_list_inst_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "smart_pledge_margin": lambda d: _run_batch(
            "smart_pledge_margin",
            lambda c: fetch_smart_pledge_margin_dates(
                client=c,
                control_store=control_store,
                # margin_detail publishes the previous session at 08:30; the
                # calendar decides which day that was, holidays included.
                trade_dates=_previous_sessions(
                    control_store, d, _MARGIN_REREAD_SESSIONS
                ),
            ),
            partition_key=str(d.year),
        ),
        "smart_share_float": lambda d: _run_batch(
            "smart_share_float",
            lambda c: fetch_smart_share_float_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
                by_ann_date=True,
            ),
            partition_key="all",
        ),
        "smart_repurchase": lambda d: _run_batch(
            "smart_repurchase",
            lambda c: fetch_smart_repurchase_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=_EVENT_WAVE_LOOKBACK_DAYS),
                end_date=d,
            ),
            partition_key="all",
        ),
        "smart_industry_flow": lambda d: _run_batch(
            "smart_industry_flow",
            lambda c: fetch_smart_industry_flow_day(
                settings=ts_settings, client=c, target_date=d
            ),
            partition_key=str(d.year),
            source="tushare_ths",
        ),
        "smart_holder_number": lambda d: _run_batch(
            "smart_holder_number",
            lambda c: fetch_smart_holder_window(
                settings=ts_settings,
                client=c,
                control_store=control_store,
                target_date=d,
                kind="number",
            ),
            partition_key="all",
        ),
        "smart_holder_trade": lambda d: _run_batch(
            "smart_holder_trade",
            lambda c: fetch_smart_holder_window(
                settings=ts_settings,
                client=c,
                control_store=control_store,
                target_date=d,
                kind="trade",
            ),
            partition_key="all",
        ),
        "ref_dividend": _ref_dividend_batch,
        "ref_industry_member": lambda _d: _run_batch(
            "ref_industry_member",
            lambda c: fetch_ref_industry_member(client=c, control_store=control_store),
            partition_key="all",
        ),
    }


def _combine_cn_macro_frames(
    bond_frame: pl.DataFrame,
    cn_series_frame: pl.DataFrame,
) -> pl.DataFrame:
    if cn_series_frame.is_empty():
        return bond_frame
    if bond_frame.is_empty():
        return cn_series_frame
    return pl.concat([bond_frame, cn_series_frame], how="diagonal_relaxed").unique(
        subset=["indicator_code", "obs_date"], keep="last"
    )


def _load_cn_macro_prior_frame(
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame | None:
    if lake_reader is None or "all" not in lake_reader.list_partitions(
        "macro_cn_macro"
    ):
        return None
    loaded = lake_reader.read_partition("macro_cn_macro", "all")
    return None if loaded.is_empty() else loaded


def _attach_tushare_cn_macro_series(
    *,
    frame: pl.DataFrame,
    degraded_reason: str | None,
    target_date: date,
    source_settings: DataSourceSettings | None,
) -> tuple[pl.DataFrame, str | None]:
    if source_settings is None or not source_settings.tushare_token:
        return frame, degraded_reason
    try:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            lookback_start = target_date - timedelta(days=_CN_MACRO_WAVE_LOOKBACK_DAYS)
            cn_series = fetch_cn_macro_series_range(
                client=client,
                start_date=lookback_start,
                end_date=target_date,
            )
        return _combine_cn_macro_frames(frame, cn_series), degraded_reason
    except Exception as exc:
        _LOGGER.warning(
            "CN macro Tushare fetch failed on %s; keeping bond yields: %s",
            target_date,
            exc,
        )
        tushare_reason = f"cn_macro_tushare_degraded:{type(exc).__name__}"
        merged_reason = (
            f"{degraded_reason};{tushare_reason}" if degraded_reason else tushare_reason
        )
        return frame, merged_reason


def _prev_or_same_open_date(
    control_store: StateControlStore | None,
    target_date: date,
) -> date:
    """Clamp non-trading target dates (e.g. Saturday weekly wave) to last open day."""
    if control_store is None:
        return target_date
    open_days = control_store.list_trading_days(
        target_date - timedelta(days=20), target_date
    )
    return open_days[-1] if open_days else target_date


def _build_cn_macro_wave_handler(
    *,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None,
    lake_reader: LakePartitionReader | None,
    control_store: StateControlStore | None = None,
    allow_empty_lake_skip: bool = True,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_cn_macro_day(target_date: date) -> WaveFetchBatch:
        effective_target = _prev_or_same_open_date(control_store, target_date)
        prior_frame = _load_cn_macro_prior_frame(lake_reader)
        try:
            if prior_frame is not None:
                result = cn_bond_provider.fetch(
                    start_date=effective_target,
                    end_date=effective_target,
                    prior_frame=prior_frame,
                )
            else:
                result = cn_bond_provider.fetch(
                    start_date=effective_target,
                    end_date=effective_target,
                )
        except EmptyLakeBondCurveUnavailableError as exc:
            # local-206 B24 & local-213 D5: empty lake first evening in Wave 1 before
            # ChinaBond publishes degrades to optional_skip; Wave 3 (22:15) runs
            # strictly with allow_empty_lake_skip=False to catch up or fail.
            if allow_empty_lake_skip and prior_frame is None:
                _LOGGER.debug(
                    "CN bond curve unavailable on empty lake (%s); degrading "
                    "macro_cn_macro to optional_skip for Wave 3 catch-up: %s",
                    effective_target,
                    exc,
                )
                return WaveFetchBatch(
                    frame=empty_lake_frame("macro_cn_macro"),
                    partition_key="all",
                    source="chinabond",
                    degraded_reason="macro_cn_macro_empty_lake_curve_not_published",
                    optional_skip=True,
                )
            raise
        frame, degraded_reason = _attach_tushare_cn_macro_series(
            frame=result.frame,
            degraded_reason=result.degraded_reason,
            target_date=effective_target,
            source_settings=source_settings,
        )
        return WaveFetchBatch(
            frame=frame,
            partition_key="all",
            source=result.provider_used,
            degraded_reason=degraded_reason,
        )

    return _fetch_cn_macro_day


def build_lake_v2_wave3_handlers(
    *,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
    control_store: StateControlStore | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 3 strict dataset overrides (B24: no empty-lake skip in Wave 3)."""
    return {
        "macro_cn_macro": _build_cn_macro_wave_handler(
            cn_bond_provider=cn_bond_provider,
            source_settings=source_settings,
            lake_reader=lake_reader,
            control_store=control_store,
            allow_empty_lake_skip=False,
        )
    }


def _build_fred_wave_handler(
    fred_key: str,
    *,
    control_store: StateControlStore | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> Callable[[date], WaveFetchBatch]:
    def _fetch_us_fred(target_date: date) -> WaveFetchBatch:
        existing: pl.DataFrame | None = None
        if lake_reader is not None and "all" in lake_reader.list_partitions(
            "macro_us_fred"
        ):
            loaded = lake_reader.read_partition("macro_us_fred", "all")
            if not loaded.is_empty():
                existing = loaded
        last_sync: date | None = None
        if control_store is not None:
            wm = control_store.get_watermark("macro_us_fred")
            if wm is not None and wm.latest_business_date is not None:
                last_sync = wm.latest_business_date
        adapter = MacroFredAdapter(api_key=fred_key)
        with adapter:
            frame = adapter.sync_alfred_incremental(
                list(FRED_INDICATORS),
                target_date=target_date,
                existing_frame=existing,
                last_sync_date=last_sync,
            )
        return WaveFetchBatch(
            frame=frame,
            partition_key="all",
            source="fred_alfred",
            merge_existing=False,
        )

    return _fetch_us_fred


def build_lake_v2_wave_handlers(
    *,
    control_store: StateControlStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Data Layer v2 dataset fetch handlers from configured upstream sources."""
    handlers: dict[str, Callable[[date], WaveFetchBatch]] = {
        "macro_cn_macro": _build_cn_macro_wave_handler(
            cn_bond_provider=cn_bond_provider,
            source_settings=source_settings,
            lake_reader=lake_reader,
            control_store=control_store,
        ),
    }

    if source_settings is not None:
        if source_settings.fred_api_key:
            handlers["macro_us_fred"] = _build_fred_wave_handler(
                source_settings.fred_api_key,
                control_store=control_store,
                lake_reader=lake_reader,
            )
        elif source_settings.tushare_token:
            handlers["macro_us_fred"] = lambda _d: WaveFetchBatch(
                frame=empty_lake_frame("macro_us_fred"),
                partition_key="all",
                source="fred_alfred",
                degraded_reason="fred_api_key_unconfigured",
                optional_skip=True,
            )

        if source_settings.tushare_token:
            handlers.update(
                _build_tushare_wave_handlers(
                    control_store=control_store,
                    ts_settings=source_settings,
                    lake_reader=lake_reader,
                    fallback_guard=fallback_guard,
                )
            )
        elif source_settings.fuyao_api_key and fallback_guard is not None:
            handlers["equity_daily"] = lambda d: _fetch_fuyao_batch(
                dataset_key="equity_daily",
                source_settings=source_settings,
                fallback_guard=fallback_guard,
                target_date=d,
                fetch_fn=lambda src: fetch_equity_daily_fuyao(
                    fuyao_source=src,
                    control_store=control_store,
                    target_date=d,
                ),
                tag_fallback=True,
            )
            handlers["index_daily"] = lambda d: _fetch_fuyao_batch(
                dataset_key="index_daily",
                source_settings=source_settings,
                fallback_guard=fallback_guard,
                target_date=d,
                fetch_fn=lambda src: fetch_index_daily_fuyao(
                    fuyao_source=src,
                    target_date=d,
                ),
            )

    return handlers


def build_lake_v2_wave4_handlers(
    *,
    control_store: StateControlStore,
    source_settings: DataSourceSettings | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 4 pre-open multi-session re-read overrides (e.g. ``etf_daily`` 3d)."""
    if source_settings is None or not source_settings.tushare_token:
        return {}

    def _etf_daily_wave4_batch(target_date: date) -> WaveFetchBatch:
        sessions = _previous_sessions(
            control_store, target_date, _ETF_WAVE4_REREAD_SESSIONS
        )
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            frame = fetch_etf_daily_dates(
                client=client,
                control_store=control_store,
                trade_dates=sessions,
                lake_reader=lake_reader,
            )
        partition_year = str(sessions[-1].year) if sessions else str(target_date.year)
        return WaveFetchBatch(
            frame=frame,
            partition_key=partition_year,
            source="tushare",
        )

    return {"etf_daily": _etf_daily_wave4_batch}


@dataclass(frozen=True, slots=True)
class LakeV2BootstrapFetchers:
    """Data-layer fetcher callbacks powering live Data Layer v2 cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: tuple[str, ...]
    alias_syncer: Callable[[], int] | None = None


_COMPACT_DATE_LEN = 8
_ISO_DATE_LEN = 10


def _previous_sessions(
    control_store: StateControlStore, day: date, count: int
) -> tuple[date, ...]:
    """The ``count`` open sessions before ``day``; raises without a calendar."""
    previous = control_store.prev_trading_day(day)
    return tuple(
        control_store.list_trading_days(
            control_store.offset_trading_days(previous, 1 - count), previous
        )
    )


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
    for opt_col in ("index_name", "index_code", "exchange", "list_date", "delist_date"):
        if opt_col in cols:
            extra_exprs.append(pl.col(opt_col).cast(pl.String).alias(opt_col))
        else:
            extra_exprs.append(pl.lit(None, dtype=pl.String).alias(opt_col))
    return raw.select(extra_exprs)


def _query_bootstrap_catalog_frames(
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Query ``stock_basic`` (L/D/P) and ``etf_basic`` (L/D/P) fail-closed.

    Per ``local-206`` B22 and ``local-209`` D3, any segment fetch error raises
    immediately rather than silently seeding an empty or partial master.
    """
    stock_frames: list[pl.DataFrame] = []
    etf_frames: list[pl.DataFrame] = []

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

    if client is not None:
        _run_queries(client)
    else:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as owned_client:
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
    return stocks, etfs


def _fetch_bootstrap_instruments(
    control_store: StateControlStore,
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None = None,
) -> list[InstrumentMasterRow]:
    rows: list[InstrumentMasterRow] = []
    stocks, funds = _query_bootstrap_catalog_frames(source_settings, client=client)
    allocator = _BootstrapIdAllocator(control_store.list_instruments())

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
                limit_pct=float(row["limit_pct"]),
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
    control_store: StateControlStore,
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
        for row in control_store.list_instruments(asset_class="stock")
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
        control_store.upsert_alias(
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
    control_store: StateControlStore,
    source_settings: DataSourceSettings,
) -> tuple[int, int]:
    """
    Refresh security master and BSE code aliases without deleting existing rows.

    Daily trading-day upsert of ``stock_basic``, ``etf_basic``, and
    ``bse_mapping`` (``local-209`` D1/D3).
    """
    if not source_settings.tushare_token:
        return 0, 0
    with TushareClient(
        settings=source_settings, token=source_settings.tushare_token
    ) as client:
        rows = _fetch_bootstrap_instruments(
            control_store, source_settings, client=client
        )
        inst_count = control_store.upsert_instruments(rows) if rows else 0
        alias_count = sync_bse_code_aliases(control_store=control_store, client=client)
    return inst_count, alias_count


def build_weekly_dividend_reconciler(
    *,
    lake_reader: LakePartitionReader,
    control_store: StateControlStore,
    capital_change_fetcher: CapitalChangeFetcherProtocol | None,
) -> Callable[[date], DividendReconciliationReport | None] | None:
    """Build isolated weekly ``eltdx`` dividend reconciler callback (local-208 D6)."""
    if capital_change_fetcher is None:
        return None

    def _reconcile(target_date: date) -> DividendReconciliationReport | None:
        primary = lake_reader.read_dataset("ref_dividend")
        if primary.is_empty():
            return None
        stocks = control_store.list_instruments(asset_class="stock")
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
            control_store=control_store,
            max_ex_date=target_date,
            instrument_lifecycles=lifecycles,
        )

    return _reconcile


_DEFAULT_BOOTSTRAP_DATASETS: tuple[str, ...] = (
    "index_daily",
    "index_valuation",
    "index_futures_basis",
    "index_weights",
    "ref_industry_member",
    "ref_dividend",
    "etf_dividend",
    "equity_financial_raw",
    "equity_financial_ttm",
    "equity_earnings_events",
    "equity_daily",
    "equity_daily_basic",
    "equity_moneyflow",
    "etf_daily",
    "smart_limit_list",
    "smart_pledge_margin",
    "smart_share_float",
    "smart_repurchase",
    "smart_holder_trade",
    "macro_cn_macro",
    "macro_fx_commodity",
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
    control_store: StateControlStore,
    lake_reader: LakePartitionReader | None,
) -> LakePartitionReader | None:
    if lake_reader is not None:
        return lake_reader
    root = control_store.state_root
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
) -> pl.DataFrame:
    spot_frames: list[pl.DataFrame] = [
        frame for frame in acc_index_by_year.values() if not frame.is_empty()
    ]
    missing_years = [y for y in expected_years if y not in fetched_index_years]
    uncovered_years: list[int] = []
    available_parts: set[str] = (
        set(lake_reader.list_partitions("index_daily"))
        if lake_reader is not None
        else set()
    )
    for year in missing_years:
        if lake_reader is not None and str(year) in available_parts:
            part = lake_reader.read_partition("index_daily", str(year))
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
                client=client, start_date=y_start, end_date=y_end
            )
            if not fetched.is_empty():
                spot_frames.append(fetched)
    if not spot_frames:
        return pl.DataFrame()
    return pl.concat(spot_frames, how="diagonal_relaxed")


def _fetch_basis_bootstrap(
    *,
    source_settings: DataSourceSettings,
    acc_index_by_year: Mapping[int, pl.DataFrame],
    fetched_index_years: set[int],
    expected_years: Sequence[int],
    lake_reader: LakePartitionReader | None,
    full_start: date,
    full_end: date,
) -> pl.DataFrame:
    with TushareClient(
        settings=source_settings, token=source_settings.tushare_token
    ) as client:
        spot = _load_bootstrap_index_spot(
            client=client,
            acc_index_by_year=acc_index_by_year,
            fetched_index_years=fetched_index_years,
            expected_years=expected_years,
            lake_reader=lake_reader,
        )
        return fetch_index_futures_basis_range(
            settings=source_settings,
            client=client,
            start_date=full_start,
            end_date=full_end,
            spot_index_daily=spot,
        )


def _fetch_ttm_bootstrap(
    *,
    control_store: StateControlStore,
    source_settings: DataSourceSettings,
    acc_fin_raw_by_year: Mapping[int, pl.DataFrame],
    acc_fina_ind_by_year: Mapping[int, pl.DataFrame],
    fetched_fin_years: set[int],
    expected_years: Sequence[int],
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    raw_frames: list[pl.DataFrame] = [
        frame for frame in acc_fin_raw_by_year.values() if not frame.is_empty()
    ]
    fina_frames: list[pl.DataFrame] = [
        frame for frame in acc_fina_ind_by_year.values() if not frame.is_empty()
    ]
    missing_years = [y for y in expected_years if y not in fetched_fin_years]
    reloaded_years: list[int] = []
    unfetched_years: list[int] = []
    available_parts = (
        set(lake_reader.list_partitions("equity_financial_raw"))
        if lake_reader is not None
        else set()
    )
    for year in missing_years:
        if lake_reader is not None and str(year) in available_parts:
            part = lake_reader.read_partition("equity_financial_raw", str(year))
            if not part.is_empty():
                raw_frames.append(part)
                reloaded_years.append(year)
                continue
        unfetched_years.append(year)
    if reloaded_years or unfetched_years:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            for year in reloaded_years:
                fina_y = fetch_equity_fina_indicator_year(
                    client=client, control_store=control_store, year=year
                )
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
            for year in unfetched_years:
                raw_y, fina_y = fetch_equity_financial_raw_year(
                    client=client, control_store=control_store, year=year
                )
                if not raw_y.is_empty():
                    raw_frames.append(raw_y)
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
    return fetch_equity_financial_ttm_from_raw(
        raw_frames=raw_frames,
        fina_frames=fina_frames,
        control_store=control_store,
    )


def _concat_or_empty(dataset_key: str, frames: list[pl.DataFrame]) -> pl.DataFrame:
    if not frames:
        return empty_lake_frame(dataset_key)
    return pl.concat(frames, how="diagonal_relaxed")


def _open_days_for_bootstrap_year(
    control_store: StateControlStore,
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
    return control_store.list_trading_days(y_start, y_end) if y_start <= y_end else []


def _clamped_bootstrap_range(
    dataset_key: str,
    start: date,
    end: date,
) -> tuple[date, date] | None:
    avail = LAKE_DATASET_SPECS[dataset_key].available_from
    eff_start = max(start, avail) if avail is not None else start
    return None if eff_start > end else (eff_start, end)


def _build_bootstrap_dispatch(
    *,
    control_store: StateControlStore,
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
    acc_fin_raw_by_year: dict[int, pl.DataFrame] = {}
    acc_fina_ind_by_year: dict[int, pl.DataFrame] = {}
    fetched_fin_years: set[int] = set()

    def _reader() -> LakePartitionReader | None:
        return _resolve_bootstrap_lake_reader(control_store, lake_reader)

    def _open_days(year: int, *, dataset_key: str | None = None) -> list[date]:
        return _open_days_for_bootstrap_year(
            control_store, year, dataset_key=dataset_key
        )

    def _clamped_range(
        dataset_key: str, start: date, end: date
    ) -> tuple[date, date] | None:
        return _clamped_bootstrap_range(dataset_key, start, end)

    def _ts(fn: Callable[[TushareClient], pl.DataFrame]) -> pl.DataFrame:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            return fn(client)

    def _fetch_idx_year(year: int) -> pl.DataFrame:
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), _today())
        frame = _ts(
            lambda c: fetch_index_daily_range(
                client=c, start_date=y_start, end_date=y_end
            )
        )
        fetched_index_years.add(year)
        if not frame.is_empty():
            acc_index_by_year[year] = frame
        return frame

    def _fetch_fin_raw(year: int) -> pl.DataFrame:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            raw_y, fina_y = fetch_equity_financial_raw_year(
                client=client, control_store=control_store, year=year
            )
        fetched_fin_years.add(year)
        if not raw_y.is_empty():
            acc_fin_raw_by_year[year] = raw_y
        if not fina_y.is_empty():
            acc_fina_ind_by_year[year] = fina_y
        return raw_y

    return {
        "macro_cn_macro": lambda _y: _combine_cn_macro_frames(
            cn_bond_provider.fetch(start_date=full_start, end_date=full_end).frame,
            _ts(
                lambda c: fetch_cn_macro_series_range(
                    client=c, start_date=full_start, end_date=full_end
                )
            ),
        ),
        "macro_us_fred": lambda _y: _fetch_fred_bootstrap_range(
            source_settings, full_start, full_end
        ),
        "index_daily": _fetch_idx_year,
        "index_valuation": lambda _y: _ts(
            lambda c: fetch_index_valuation_range(
                client=c, start_date=full_start, end_date=full_end
            )
        ),
        "index_futures_basis": lambda _y: (
            _fetch_basis_bootstrap(
                source_settings=source_settings,
                acc_index_by_year=acc_index_by_year,
                fetched_index_years=fetched_index_years,
                expected_years=expected_years,
                lake_reader=_reader(),
                full_start=bounds[0],
                full_end=bounds[1],
            )
            if (bounds := _clamped_range("index_futures_basis", full_start, full_end))
            is not None
            else empty_lake_frame("index_futures_basis")
        ),
        "ref_industry_member": lambda _y: _ts(
            lambda c: fetch_ref_industry_member(client=c, control_store=control_store)
        ),
        "equity_financial_raw": _fetch_fin_raw,
        "equity_financial_ttm": lambda _y: _fetch_ttm_bootstrap(
            control_store=control_store,
            source_settings=source_settings,
            acc_fin_raw_by_year=acc_fin_raw_by_year,
            acc_fina_ind_by_year=acc_fina_ind_by_year,
            fetched_fin_years=fetched_fin_years,
            expected_years=list(range(max(2007, start_year - 2), end_year + 1)),
            lake_reader=_reader(),
        ),
        "equity_earnings_events": lambda _y: _ts(
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                control_store=control_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "equity_daily": lambda y: _ts(
            lambda c: fetch_equity_daily_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "equity_daily_basic": lambda y: _ts(
            lambda c: fetch_equity_daily_basic_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "equity_moneyflow": lambda y: _ts(
            lambda c: fetch_equity_moneyflow_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y, dataset_key="equity_moneyflow"),
            )
        ),
        "etf_daily": lambda y: _ts(
            lambda c: fetch_etf_daily_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y),
                lake_reader=_reader(),
            )
        ),
        "equity_cyq_perf": lambda y: _ts(
            lambda c: fetch_equity_cyq_perf_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y, dataset_key="equity_cyq_perf"),
            )
        ),
        "ref_dividend": lambda _y: _ts(
            lambda c: fetch_ref_dividend_history(
                client=c,
                control_store=control_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "etf_dividend": lambda _y: _ts(
            lambda c: fetch_etf_dividend_range(
                client=c,
                control_store=control_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "index_weights": lambda y: _ts(
            lambda c: fetch_index_weights_range(
                client=c,
                control_store=control_store,
                start_date=max(full_start, date(y, 1, 1)),
                end_date=min(full_end, date(y, 12, 31)),
            )
        ),
        "macro_fx_commodity": lambda _y: _ts(
            lambda c: fetch_macro_fx_commodity_range(
                client=c, start_date=full_start, end_date=full_end
            )
        ),
        "smart_top_list_inst": lambda y: _ts(
            lambda c: fetch_smart_top_list_inst_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y, dataset_key="smart_top_list_inst"),
            )
        ),
        "smart_industry_flow": lambda y: _ts(
            lambda c: fetch_smart_industry_flow_dates(
                settings=source_settings,
                client=c,
                trade_dates=_open_days(y, dataset_key="smart_industry_flow"),
            )
        ),
        "smart_holder_number": lambda _y: _ts(
            lambda c: fetch_smart_holder_window(
                settings=source_settings,
                client=c,
                control_store=control_store,
                target_date=full_end,
                kind="number",
                lookback_days=max(1, (full_end - full_start).days),
            )
        ),
        "smart_holder_trade": lambda _y: _ts(
            lambda c: fetch_smart_holder_window(
                settings=source_settings,
                client=c,
                control_store=control_store,
                target_date=full_end,
                kind="trade",
                lookback_days=max(1, (full_end - full_start).days),
            )
        ),
        "smart_limit_list": lambda y: _ts(
            lambda c: fetch_smart_limit_list_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y, dataset_key="smart_limit_list"),
            )
        ),
        "smart_pledge_margin": lambda y: _ts(
            lambda c: fetch_smart_pledge_margin_dates(
                client=c,
                control_store=control_store,
                trade_dates=_open_days(y, dataset_key="smart_pledge_margin"),
            )
        ),
        "smart_share_float": lambda _y: _ts(
            lambda c: fetch_smart_share_float_range(
                client=c,
                control_store=control_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
        "smart_repurchase": lambda _y: _ts(
            lambda c: fetch_smart_repurchase_range(
                client=c,
                control_store=control_store,
                start_date=full_start,
                end_date=full_end,
            )
        ),
    }


def build_lake_v2_bootstrap_fetchers(
    *,
    control_store: StateControlStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings,
    start_year: int,
    end_year: int,
    dataset_keys: Sequence[str] | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> LakeV2BootstrapFetchers:
    """Build live bootstrap fetchers for calendar, instruments, and core datasets."""
    if not source_settings.tushare_token:
        msg = "Live bootstrap requires a configured Tushare token"
        raise ValueError(msg)

    def _fetch_calendar() -> list[tuple[date, bool]]:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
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
            selected_keys.append("macro_us_fred")

    dispatch = _build_bootstrap_dispatch(
        control_store=control_store,
        cn_bond_provider=cn_bond_provider,
        source_settings=source_settings,
        start_year=start_year,
        end_year=end_year,
        lake_reader=lake_reader,
    )

    def _fetch_dataset(dataset_key: str, year: int) -> pl.DataFrame:
        fetcher = dispatch.get(dataset_key)
        return fetcher(year) if fetcher is not None else pl.DataFrame()

    def _sync_aliases() -> int:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            return sync_bse_code_aliases(control_store=control_store, client=client)

    return LakeV2BootstrapFetchers(
        calendar_fetcher=_fetch_calendar,
        instrument_fetcher=lambda: _fetch_bootstrap_instruments(
            control_store, source_settings
        ),
        yearly_dataset_fetcher=_fetch_dataset,
        dataset_keys=tuple(selected_keys),
        alias_syncer=_sync_aliases,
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
