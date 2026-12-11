"""Data-layer runtime helpers for Data Layer v2 CLI and read-only proxy probe."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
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
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.indicators import FRED_INDICATORS
from ditto_data.sources.tushare.adapters.smart_money_v2 import (
    SmartMoneyV2TushareAdapter,
)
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


def _attach_instrument_ids(
    frame: pl.DataFrame,
    store: StateControlStore,
) -> pl.DataFrame:
    if frame.is_empty() or "ts_code" not in frame.columns:
        return frame
    codes = frame.get_column("ts_code").drop_nulls().unique().to_list()
    mapping = {
        str(code): iid
        for code in codes
        if (iid := store.resolve_instrument_id(str(code))) is not None
    }
    if not mapping:
        return frame.head(0).with_columns(
            pl.lit(None, dtype=pl.Int64).alias("instrument_id")
        )
    id_df = pl.DataFrame(
        {
            "ts_code": list(mapping.keys()),
            "instrument_id": list(mapping.values()),
        },
        schema={"ts_code": pl.String, "instrument_id": pl.Int64},
    )
    return frame.join(id_df, on="ts_code", how="inner")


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
        ts_settings = source_settings

        def _fetch_industry_flow(target_date: date) -> WaveFetchBatch:
            with TushareClient(
                settings=ts_settings, token=ts_settings.tushare_token
            ) as client:
                adapter = SmartMoneyV2TushareAdapter(
                    settings=ts_settings, _client=client
                )
                frame = adapter.fetch_industry_flow_ths(
                    trade_date=target_date.strftime("%Y%m%d")
                )
            return WaveFetchBatch(
                frame=frame,
                partition_key=str(target_date.year),
                source="tushare_ths",
            )

        def _fetch_holder_number(target_date: date) -> WaveFetchBatch:
            with TushareClient(
                settings=ts_settings, token=ts_settings.tushare_token
            ) as client:
                adapter = SmartMoneyV2TushareAdapter(
                    settings=ts_settings, _client=client
                )
                raw = adapter.fetch_holder_number(
                    start_date=(target_date - timedelta(days=7)).strftime("%Y%m%d"),
                    end_date=target_date.strftime("%Y%m%d"),
                )
            enriched = _attach_instrument_ids(raw, control_store)
            return WaveFetchBatch(
                frame=enriched,
                partition_key="all",
                source="tushare",
            )

        def _fetch_holder_trade(target_date: date) -> WaveFetchBatch:
            with TushareClient(
                settings=ts_settings, token=ts_settings.tushare_token
            ) as client:
                adapter = SmartMoneyV2TushareAdapter(
                    settings=ts_settings, _client=client
                )
                raw = adapter.fetch_holder_trade(
                    start_date=(target_date - timedelta(days=7)).strftime("%Y%m%d"),
                    end_date=target_date.strftime("%Y%m%d"),
                )
            enriched = _attach_instrument_ids(raw, control_store)
            return WaveFetchBatch(
                frame=enriched,
                partition_key="all",
                source="tushare",
            )

        handlers["smart_industry_flow"] = _fetch_industry_flow
        handlers["smart_holder_number"] = _fetch_holder_number
        handlers["smart_holder_trade"] = _fetch_holder_trade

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
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}.get(suffix, suffix)


def _fetch_bootstrap_instruments(
    control_store: StateControlStore,
    source_settings: DataSourceSettings,
) -> list[InstrumentMasterRow]:
    rows: list[InstrumentMasterRow] = []
    with TushareClient(
        settings=source_settings, token=source_settings.tushare_token
    ) as client:
        stocks = client.query(
            "stock_basic",
            "ts_code,symbol,name,exchange,market,list_date,delist_date,list_status",
            list_status="L",
        )
        funds = client.query(
            "fund_basic",
            "ts_code,name,market,list_date,delist_date,status",
            market="E",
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
    return rows


def build_lake_v2_bootstrap_fetchers(
    *,
    control_store: StateControlStore,
    cn_bond_provider: CnBondYieldProvider,
    source_settings: DataSourceSettings,
    start_year: int,
    end_year: int,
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
                end_date=f"{end_year}1231",
            )
        rows: list[tuple[date, bool]] = []
        for row in df.iter_rows(named=True):
            cal_day = _parse_yyyymmdd(row.get("cal_date"))
            if cal_day is not None:
                rows.append((cal_day, bool(int(row.get("is_open") or 0))))
        return rows

    def _fetch_instruments() -> list[InstrumentMasterRow]:
        return _fetch_bootstrap_instruments(control_store, source_settings)

    dataset_keys: list[str] = ["macro_cn_macro"]
    if source_settings.fred_api_key:
        dataset_keys.append("macro_us_fred")

    def _fetch_dataset(dataset_key: str, _year: int) -> pl.DataFrame:
        start_d = date(start_year, 1, 1)
        end_d = min(date(end_year, 12, 31), date.today())
        if dataset_key == "macro_cn_macro":
            return cn_bond_provider.fetch(start_date=start_d, end_date=end_d).frame
        if dataset_key == "macro_us_fred" and source_settings.fred_api_key:
            adapter = MacroFredAdapter(api_key=source_settings.fred_api_key)
            with adapter:
                return adapter.fetch_alfred_vintages(
                    list(FRED_INDICATORS),
                    start_date=start_d.isoformat(),
                    end_date=end_d.isoformat(),
                )
        return pl.DataFrame()

    return LakeV2BootstrapFetchers(
        calendar_fetcher=_fetch_calendar,
        instrument_fetcher=_fetch_instruments,
        yearly_dataset_fetcher=_fetch_dataset,
        dataset_keys=tuple(dataset_keys),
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
