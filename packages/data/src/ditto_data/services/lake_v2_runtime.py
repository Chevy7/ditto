"""Data-layer runtime helpers for Data Layer v2 CLI, waves, bootstrap, and probe."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import (
    FuyaoEmergencyFallbackGuard,
    validate_explicit_data_roots,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.etf_rules import classify_etf_rules
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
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
    fetch_ref_dividend_range,
    fetch_ref_industry_member,
    fetch_smart_holder_window,
    fetch_smart_industry_flow_day,
    fetch_smart_limit_list_dates,
    fetch_smart_pledge_margin_dates,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
)
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.indicators import FRED_INDICATORS
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import (
    ProxyProbeReport,
    TushareProxyProbe,
)
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore

__all__ = [
    "LakeV2BootstrapFetchers",
    "LakeV2RuntimeBundle",
    "WaveFetchBatch",
    "build_lake_v2_bootstrap_fetchers",
    "build_lake_v2_runtime",
    "build_lake_v2_wave_handlers",
    "run_readonly_proxy_probe",
]


@dataclass(frozen=True, slots=True)
class WaveFetchBatch:
    """Data-layer batch returned by one Data Layer v2 wave fetch handler."""

    frame: pl.DataFrame
    partition_key: str
    source: str = "tushare"
    degraded_reason: str | None = None
    optional_skip: bool = False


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
    backup_service: SQLiteBackupService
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
    backup = SQLiteBackupService(
        db_path=store.db_path,
        backup_dir=validated_state / "backups",
    )
    fallback = FuyaoEmergencyFallbackGuard(state_root=validated_state)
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
        backup_service=backup,
        fallback_guard=fallback,
        cn_bond_provider=bond,
    )


def _build_tushare_wave_handlers(
    *,
    control_store: StateControlStore,
    ts_settings: DataSourceSettings,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    def _run_batch(
        fn: Callable[[TushareClient], pl.DataFrame],
        *,
        partition_key: str,
        source: str = "tushare",
    ) -> WaveFetchBatch:
        with TushareClient(
            settings=ts_settings, token=ts_settings.tushare_token
        ) as client:
            frame = fn(client)
        return WaveFetchBatch(frame=frame, partition_key=partition_key, source=source)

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

        return _run_batch(_fetch, partition_key="all")

    return {
        "equity_daily": lambda d: _run_batch(
            lambda c: fetch_equity_daily_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_daily_basic": lambda d: _run_batch(
            lambda c: fetch_equity_daily_basic_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_moneyflow": lambda d: _run_batch(
            lambda c: fetch_equity_moneyflow_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "equity_earnings_events": lambda d: _run_batch(
            lambda c: fetch_equity_earnings_events_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=7),
                end_date=d,
            ),
            partition_key="all",
        ),
        "etf_daily": lambda d: _run_batch(
            lambda c: fetch_etf_daily_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "index_daily": lambda d: _run_batch(
            lambda c: fetch_index_daily_range(client=c, start_date=d, end_date=d),
            partition_key=str(d.year),
        ),
        "index_valuation": lambda d: _run_batch(
            lambda c: fetch_index_valuation_range(client=c, start_date=d, end_date=d),
            partition_key="all",
        ),
        "index_futures_basis": _basis_batch,
        "smart_limit_list": lambda d: _run_batch(
            lambda c: fetch_smart_limit_list_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "smart_pledge_margin": lambda d: _run_batch(
            lambda c: fetch_smart_pledge_margin_dates(
                client=c, control_store=control_store, trade_dates=(d,)
            ),
            partition_key=str(d.year),
        ),
        "smart_share_float": lambda d: _run_batch(
            lambda c: fetch_smart_share_float_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=7),
                end_date=d,
            ),
            partition_key="all",
        ),
        "smart_repurchase": lambda d: _run_batch(
            lambda c: fetch_smart_repurchase_range(
                client=c,
                control_store=control_store,
                start_date=d - timedelta(days=7),
                end_date=d,
            ),
            partition_key="all",
        ),
        "smart_industry_flow": lambda d: _run_batch(
            lambda c: fetch_smart_industry_flow_day(
                settings=ts_settings, client=c, target_date=d
            ),
            partition_key=str(d.year),
            source="tushare_ths",
        ),
        "smart_holder_number": lambda d: _run_batch(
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
            lambda c: fetch_smart_holder_window(
                settings=ts_settings,
                client=c,
                control_store=control_store,
                target_date=d,
                kind="trade",
            ),
            partition_key="all",
        ),
        "ref_dividend": lambda d: _run_batch(
            lambda c: fetch_ref_dividend_range(
                client=c, control_store=control_store, target_date=d
            ),
            partition_key="all",
        ),
        "ref_industry_member": lambda _d: _run_batch(
            lambda c: fetch_ref_industry_member(client=c, control_store=control_store),
            partition_key="all",
        ),
    }


def build_lake_v2_wave_handlers(
    *,
    control_store: StateControlStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings | None = None,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Data Layer v2 dataset fetch handlers from configured upstream sources."""

    def _fetch_cn_bond_day(target_date: date) -> WaveFetchBatch:
        result = cn_bond_provider.fetch(start_date=target_date, end_date=target_date)
        return WaveFetchBatch(
            frame=result.frame,
            partition_key="all",
            source=result.provider_used,
            degraded_reason=result.degraded_reason,
        )

    handlers: dict[str, Callable[[date], WaveFetchBatch]] = {
        "macro_cn_macro": _fetch_cn_bond_day,
    }

    if source_settings is not None and source_settings.fred_api_key:
        fred_key = source_settings.fred_api_key

        def _fetch_us_fred(target_date: date) -> WaveFetchBatch:
            window_start = (target_date - timedelta(days=35)).isoformat()
            adapter = MacroFredAdapter(api_key=fred_key)
            with adapter:
                frame = adapter.fetch_alfred_vintages(
                    list(FRED_INDICATORS),
                    start_date=window_start,
                    end_date=target_date.isoformat(),
                )
            return WaveFetchBatch(
                frame=frame,
                partition_key="all",
                source="fred_alfred",
            )

        handlers["macro_us_fred"] = _fetch_us_fred

    if source_settings is not None and source_settings.tushare_token:
        handlers.update(
            _build_tushare_wave_handlers(
                control_store=control_store,
                ts_settings=source_settings,
            )
        )

    return handlers


@dataclass(frozen=True, slots=True)
class LakeV2BootstrapFetchers:
    """Data-layer fetcher callbacks powering live Data Layer v2 cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: tuple[str, ...]


_COMPACT_DATE_LEN = 8
_ISO_DATE_LEN = 10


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


def _fetch_bootstrap_instruments(
    control_store: StateControlStore,
    source_settings: DataSourceSettings,
) -> list[InstrumentMasterRow]:
    rows: list[InstrumentMasterRow] = []
    stock_frames: list[pl.DataFrame] = []
    with TushareClient(
        settings=source_settings, token=source_settings.tushare_token
    ) as client:
        for list_status in ("L", "D", "P"):
            try:
                part = client.query(
                    "stock_basic",
                    "ts_code,symbol,name,exchange,market,"
                    + "list_date,delist_date,list_status",
                    list_status=list_status,
                )
            except Exception:
                part = pl.DataFrame()
            if not part.is_empty():
                stock_frames.append(part)
        funds = client.query(
            "fund_basic",
            "ts_code,name,market,list_date,delist_date,status",
            market="E",
        )

    stocks = (
        pl.concat(stock_frames, how="diagonal_relaxed").unique(
            subset=["ts_code"], keep="first"
        )
        if stock_frames
        else pl.DataFrame()
    )
    next_stock_id = 1_000_001
    for row in stocks.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        existing = control_store.resolve_instrument_id(ts_code)
        iid = existing if existing is not None else next_stock_id
        next_stock_id = max(next_stock_id, iid + 1)
        rows.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=str(row.get("symbol") or ts_code.split(".", maxsplit=1)[0]),
                name=str(row.get("name") or ts_code),
                asset_class="stock",
                exchange=str(row.get("exchange") or _exchange_from_ts_code(ts_code)),
                board=str(row["market"]) if row.get("market") else None,
                list_date=_parse_yyyymmdd(row.get("list_date")),
                delist_date=_parse_yyyymmdd(row.get("delist_date")),
                is_active=str(row.get("list_status") or "L") == "L",
            )
        )

    etfs = classify_etf_rules(funds) if not funds.is_empty() else pl.DataFrame()
    next_etf_id = 2_000_001
    for row in etfs.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        existing = control_store.resolve_instrument_id(ts_code)
        iid = existing if existing is not None else next_etf_id
        next_etf_id = max(next_etf_id, iid + 1)
        rows.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=str(row.get("name") or ts_code),
                asset_class="etf",
                exchange=_exchange_from_ts_code(ts_code),
                list_date=_parse_yyyymmdd(row.get("list_date")),
                delist_date=_parse_yyyymmdd(row.get("delist_date")),
                is_active=str(row.get("status") or "L") == "L",
                etf_category=str(row["etf_category"]),
                settlement_cycle=int(row["settlement_cycle"]),
                limit_pct=float(row["limit_pct"]),
                nav_lag_days=int(row["nav_lag_days"]),
            )
        )

    next_index_id = 3_000_001
    for idx_code in CORE_CN_INDICES:
        existing = control_store.resolve_instrument_id(idx_code)
        iid = existing if existing is not None else next_index_id
        next_index_id = max(next_index_id, iid + 1)
        rows.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=idx_code,
                ticker=idx_code.split(".", maxsplit=1)[0],
                name=idx_code,
                asset_class="index",
                exchange=_exchange_from_ts_code(idx_code),
                is_active=True,
            )
        )
    return rows


_DEFAULT_BOOTSTRAP_DATASETS: tuple[str, ...] = (
    "index_daily",
    "index_valuation",
    "index_futures_basis",
    "ref_industry_member",
    "equity_financial_raw",
    "equity_financial_ttm",
    "equity_earnings_events",
    "equity_daily",
    "equity_daily_basic",
    "etf_daily",
    "macro_cn_macro",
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
    state_parent = control_store.state_root.parent
    for candidate in (state_parent / "lake", state_parent / "data" / "lake"):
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
    today = date.today()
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
    if missing_years and lake_reader is not None:
        available_parts = set(lake_reader.list_partitions("equity_financial_raw"))
        for year in missing_years:
            if str(year) in available_parts:
                part = lake_reader.read_partition("equity_financial_raw", str(year))
                if not part.is_empty():
                    raw_frames.append(part)
                    reloaded_years.append(year)
    if reloaded_years:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            for year in reloaded_years:
                fina_y = fetch_equity_fina_indicator_year(
                    client=client, control_store=control_store, year=year
                )
                if not fina_y.is_empty():
                    fina_frames.append(fina_y)
    return fetch_equity_financial_ttm_from_raw(
        raw_frames=raw_frames,
        fina_frames=fina_frames,
        control_store=control_store,
    )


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
    full_end = min(date(end_year, 12, 31), date.today())
    expected_years = tuple(range(start_year, end_year + 1))
    acc_index_by_year: dict[int, pl.DataFrame] = {}
    fetched_index_years: set[int] = set()
    acc_fin_raw_by_year: dict[int, pl.DataFrame] = {}
    acc_fina_ind_by_year: dict[int, pl.DataFrame] = {}
    fetched_fin_years: set[int] = set()

    def _reader() -> LakePartitionReader | None:
        return _resolve_bootstrap_lake_reader(control_store, lake_reader)

    def _open_days(year: int) -> list[date]:
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), date.today())
        return (
            control_store.list_trading_days(y_start, y_end) if y_start <= y_end else []
        )

    def _ts(fn: Callable[[TushareClient], pl.DataFrame]) -> pl.DataFrame:
        with TushareClient(
            settings=source_settings, token=source_settings.tushare_token
        ) as client:
            return fn(client)

    def _fetch_idx_year(year: int) -> pl.DataFrame:
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), date.today())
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
        "macro_cn_macro": lambda _y: (
            cn_bond_provider.fetch(start_date=full_start, end_date=full_end).frame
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
        "index_futures_basis": lambda _y: _fetch_basis_bootstrap(
            source_settings=source_settings,
            acc_index_by_year=acc_index_by_year,
            fetched_index_years=fetched_index_years,
            expected_years=expected_years,
            lake_reader=_reader(),
            full_start=full_start,
            full_end=full_end,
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
            expected_years=expected_years,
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
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "equity_daily_basic": lambda y: _ts(
            lambda c: fetch_equity_daily_basic_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "equity_moneyflow": lambda y: _ts(
            lambda c: fetch_equity_moneyflow_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "etf_daily": lambda y: _ts(
            lambda c: fetch_etf_daily_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "smart_limit_list": lambda y: _ts(
            lambda c: fetch_smart_limit_list_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
            )
        ),
        "smart_pledge_margin": lambda y: _ts(
            lambda c: fetch_smart_pledge_margin_dates(
                client=c, control_store=control_store, trade_dates=_open_days(y)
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

    return LakeV2BootstrapFetchers(
        calendar_fetcher=_fetch_calendar,
        instrument_fetcher=lambda: _fetch_bootstrap_instruments(
            control_store, source_settings
        ),
        yearly_dataset_fetcher=_fetch_dataset,
        dataset_keys=tuple(selected_keys),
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
        report: ProxyProbeReport = probe.run(
            probe_trade_date=probe_date or date.today()
        )
    return report.to_dict()
