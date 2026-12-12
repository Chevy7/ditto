"""Shared Lake v2 + QueryClock test fixture helpers for application/backend tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_application.lake_market import LakeMarketReader
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import (
    IngestionRunInput,
    InstrumentMasterRow,
    StateControlStore,
)

_FRIDAY = 5


@dataclass(frozen=True, slots=True)
class LakeV2Fixture:
    """Self-contained temporary Tier 1 Lake + Tier 2 SQLite Control Store."""

    root: Path
    lake_root: Path
    state_root: Path
    store: StateControlStore
    writer: LakePartitionWriter
    reader: LakePartitionReader
    cache: LakeHotCache
    lake_query: LakeQueryService
    lake_market: LakeMarketReader


def build_lake_fixture(tmp_path: Path, name: str = "lake_v2") -> LakeV2Fixture:
    """Construct an isolated Lake v2 test stack under ``tmp_path``."""
    root = tmp_path / name
    lake_root = root / "lake"
    state_root = root / "state"
    lake_root.mkdir(parents=True, exist_ok=True)
    store = StateControlStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    reader = LakePartitionReader(lake_root)
    cache = LakeHotCache(reader=reader, control_store=store)
    lake_query = LakeQueryService(cache=cache, control_store=store)
    lake_market = LakeMarketReader(lake_query=lake_query, control_store=store)
    return LakeV2Fixture(
        root=root,
        lake_root=lake_root,
        state_root=state_root,
        store=store,
        writer=writer,
        reader=reader,
        cache=cache,
        lake_query=lake_query,
        lake_market=lake_market,
    )


def seed_weekday_calendar(
    store: StateControlStore,
    start: date,
    end: date,
    *,
    exchange: str = "SSE",
    closed_days: set[date] | None = None,
) -> list[date]:
    """Seed weekday trading calendar in ``[start, end]`` and return open days."""
    closed = closed_days or set()
    all_days = pl.date_range(start, end, eager=True).to_list()
    entries = [
        (day, day.isoweekday() <= _FRIDAY and day not in closed) for day in all_days
    ]
    store.upsert_trading_calendar(exchange, entries)
    return [day for day, is_open in entries if is_open]


def seed_instruments(
    store: StateControlStore,
    instrument_ids: Sequence[int],
    *,
    asset_class: Literal["stock", "etf", "index"] = "stock",
    list_dates: Mapping[int, date] | None = None,
    delist_dates: Mapping[int, date] | None = None,
    ts_codes: Mapping[int, str] | None = None,
) -> None:
    """Seed ``instrument_master`` rows for ``instrument_ids``."""
    listed = list_dates or {}
    delisted = delist_dates or {}
    codes = ts_codes or {}
    rows = []
    for raw_id in instrument_ids:
        iid = int(raw_id)
        ts_code = codes.get(iid, f"{iid % 1_000_000:06d}.SH")
        ticker = ts_code.split(".")[0]
        rows.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=ticker,
                name=f"Inst {iid}",
                asset_class=asset_class,
                exchange="SSE",
                list_date=listed.get(iid, date(2010, 1, 1)),
                delist_date=delisted.get(iid),
                is_active=delisted.get(iid) is None,
            )
        )
    store.upsert_instruments(rows)


_DEFAULT_TS_CODE_EXPR = (
    (pl.col("instrument_id") % 1_000_000)
    .cast(pl.String)
    .str.zfill(6)
    .add(pl.lit(".SH"))
)

_EQUITY_BAR_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
    ("ts_code", _DEFAULT_TS_CODE_EXPR),
    ("board", pl.lit("main")),
    ("open", pl.col("close")),
    ("high", pl.col("close")),
    ("low", pl.col("close")),
    ("pre_close", pl.col("close")),
    ("volume", pl.lit(10_000.0)),
    ("amount", pl.col("close") * 10_000.0),
    ("adj_factor", pl.lit(1.0)),
    ("up_limit", pl.col("close") * 1.1),
    ("down_limit", pl.col("close") * 0.9),
    ("limit_rule", pl.lit("main_10pct")),
    ("is_suspended", pl.lit(False)),
    ("is_st", pl.lit(False)),
    ("is_limit_up", pl.lit(False)),
    ("is_limit_down", pl.lit(False)),
    ("is_one_word_limit", pl.lit(False)),
    ("adj_status", pl.lit("normal")),
    ("source", pl.lit("tushare")),
)

_ETF_BAR_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
    ("ts_code", _DEFAULT_TS_CODE_EXPR),
    ("etf_category", pl.lit("broad_index")),
    ("open", pl.col("close")),
    ("high", pl.col("close")),
    ("low", pl.col("close")),
    ("pre_close", pl.col("close")),
    ("volume", pl.lit(10_000.0)),
    ("amount", pl.col("close") * 10_000.0),
    ("fund_adj", pl.lit(1.0)),
    ("adj_status", pl.lit("normal")),
    ("unit_nav", pl.lit(None, dtype=pl.Float64)),
    ("accum_nav", pl.lit(None, dtype=pl.Float64)),
    ("nav_premium_rate", pl.lit(None, dtype=pl.Float64)),
    ("lagged_premium_rate", pl.lit(None, dtype=pl.Float64)),
    ("fund_share", pl.lit(None, dtype=pl.Float64)),
    ("share_change_1d", pl.lit(None, dtype=pl.Float64)),
    ("est_net_flow_cny", pl.lit(None, dtype=pl.Float64)),
    ("nav_as_of_date", pl.lit(None, dtype=pl.Date)),
    ("nav_available_date", pl.lit(None, dtype=pl.Date)),
    ("share_as_of_date", pl.lit(None, dtype=pl.Date)),
    ("settlement_cycle", pl.lit(1, dtype=pl.Int64)),
    ("limit_pct", pl.lit(0.10, dtype=pl.Float64)),
    ("source", pl.lit("tushare")),
)


def _apply_column_defaults(
    df: pl.DataFrame, defaults: Sequence[tuple[str, pl.Expr]]
) -> pl.DataFrame:
    if df.height == 0:
        return df
    existing = set(df.columns)
    exprs = [expr.alias(name) for name, expr in defaults if name not in existing]
    return df.with_columns(exprs) if exprs else df


def write_equity_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    partition_key: str | None = None,
) -> None:
    """Fill optional ``equity_daily`` columns and commit year-partitioned Parquet."""
    df = frame.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    df = _apply_column_defaults(df, _EQUITY_BAR_DEFAULTS)
    _write_by_year(writer, "equity_daily", df, "trade_date", partition_key)


def write_etf_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    partition_key: str | None = None,
) -> None:
    """Fill optional ``etf_daily`` columns and commit year-partitioned Parquet."""
    df = frame.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    df = _apply_column_defaults(df, _ETF_BAR_DEFAULTS)
    _write_by_year(writer, "etf_daily", df, "trade_date", partition_key)


def write_index_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    partition_key: str | None = None,
) -> None:
    """Fill optional ``index_daily`` columns and commit year-partitioned Parquet."""
    df = frame.with_columns(
        pl.col("index_code").cast(pl.String),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    defaults: list[pl.Expr] = []
    if "market" not in df.columns:
        defaults.append(pl.lit("CN").alias("market"))
    for col in ("open", "high", "low", "pre_close"):
        if col not in df.columns:
            defaults.append(pl.col("close").alias(col))
    if "volume" not in df.columns:
        defaults.append(pl.lit(100_000.0).alias("volume"))
    if "amount" not in df.columns:
        defaults.append((pl.col("close") * 100_000.0).alias("amount"))
    if "pct_change" not in df.columns:
        defaults.append(pl.lit(0.0).alias("pct_change"))
    if defaults and df.height > 0:
        df = df.with_columns(defaults)
    _write_by_year(writer, "index_daily", df, "trade_date", partition_key)


def _write_by_year(
    writer: LakePartitionWriter,
    dataset_key: str,
    frame: pl.DataFrame,
    date_col: str,
    partition_key: str | None,
) -> None:
    if partition_key is not None:
        writer.write_partition(dataset_key, frame, partition_key=partition_key)
        return
    if frame.is_empty():
        return
    years = sorted(frame[date_col].dt.year().unique().to_list())
    for yr in years:
        part = frame.filter(pl.col(date_col).dt.year() == yr)
        writer.write_partition(dataset_key, part, partition_key=str(yr))


def materialize_lake_factor(
    client,
    root: Path,
    lake_market: LakeMarketReader,
    *,
    factor_id: str,
    expression: str,
    start: str,
    end: str,
    adj: str = "none",
    dataset_key: str = "equity_daily",
    version: int = 1,
):
    """Materialize one derived factor through the real Lake v2 orchestrator."""
    from dataclasses import asdict

    from ditto_application.processes.materialization.orchestrator import (
        DerivedMaterializationOrchestrator,
        MaterializationRuntimePorts,
    )
    from ditto_application.processes.materialization.runtime_input_provider import (
        RuntimeDerivedInputProvider,
    )
    from ditto_features.compile_cache import SQLiteCompileCache
    from ditto_features.derived_types import (
        DerivedRole,
        DerivedSpec,
        MaterializationProfile,
    )
    from ditto_features.materialization.contracts import DerivedMaterializationRequest
    from ditto_features.materialization.models import (
        DerivedRunMode,
        DerivedRunTrigger,
    )
    from ditto_features.models.derived import DerivedSpecRecord, DerivedVersionRecord
    from ditto_features.services.derived.artifact_persistence_service import (
        ArtifactPersistenceService,
    )
    from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
    from ditto_features.services.derived_catalog_service import DerivedCatalogService
    from ditto_features.storage.sqlite.derived import (
        SQLiteDerivedCatalogReader,
        SQLiteDerivedCatalogWriter,
    )
    from ditto_kernel.strategy import ExecutionPolicy

    catalog = DerivedCatalogService(
        catalog_reader=SQLiteDerivedCatalogReader(client),
        catalog_writer=SQLiteDerivedCatalogWriter(client),
    )
    spec = DerivedSpec(
        id=factor_id,
        version=version,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
        execution_policy=ExecutionPolicy(adj_type=adj),
    )
    catalog.save_spec(
        DerivedSpecRecord(
            derived_id=factor_id,
            version=version,
            role="factor",
            materialization_profile="SERIES",
            spec_hash="f" * 64,
            spec_json=asdict(spec),
            created_at="2027-01-01T00:00:00Z",
        )
    )
    catalog.save_version(
        DerivedVersionRecord(
            derived_id=factor_id,
            version=version,
            status="published",
            engine_version="expr-v3",
            is_online=False,
            is_primary=True,
            created_at="2027-01-01T00:00:00Z",
            updated_at=None,
        )
    )
    from ditto_application.research_dataset_inputs import verify_lake_input_version

    version_id = lake_market.version_id(dataset_key)
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=root,
        check_input_version=lambda ident: verify_lake_input_version(lake_market, ident),
    )
    orchestrator = DerivedMaterializationOrchestrator(
        MaterializationRuntimePorts(
            catalog_service=catalog,
            compile_cache_service=SQLiteCompileCache(client),
            input_provider=RuntimeDerivedInputProvider(
                lake_market=lake_market,
                catalog_service=catalog,
                artifact_root=root,
            ),
            artifact_writer=ArtifactPersistenceService(root),
            artifact_reader=reader,
        )
    )
    result = orchestrator.materialize(
        DerivedMaterializationRequest(
            derived_id=factor_id,
            version=version,
            mode=DerivedRunMode.FULL,
            trigger=DerivedRunTrigger.MANUAL,
            request_start=start,
            request_end=end,
            source_snapshot_id=version_id,
        )
    )
    return reader, result, version_id


def prepare_lake_selection_request(
    tmp_path: Path,
    request,
    *,
    delist_on: date | None = None,
):
    """Build a ready Lake v2 fixture and bind ``CreateSelectionRunRequest`` to it."""
    from dataclasses import replace

    from ditto_application.lake_market import clock_from_cutoff
    from ditto_application.processes.selection.admission import FieldRequirement
    from ditto_application.processes.selection.facade import (
        EtfSelectionSpecDraft,
        _consumed_fields,
        lake_universe_snapshot_id,
    )
    from ditto_data.services.historical_universe import (
        project_historical_universe_from_lake,
    )

    fx = build_lake_fixture(tmp_path, name="selection_lake")
    clock = clock_from_cutoff(request.publication_cutoff)
    as_of_day = clock.as_of_date
    is_etf = isinstance(request.selection_spec, EtfSelectionSpecDraft)
    asset_class: Literal["stock", "etf"] = "etf" if is_etf else "stock"
    dataset_key = "etf_daily" if is_etf else "equity_daily"

    seed_weekday_calendar(
        fx.store, date(as_of_day.year, 1, 1), date(as_of_day.year, 12, 31)
    )
    ids = [int(item.instrument_id) for item in request.instruments] or [1_000_001]
    seed_instruments(
        fx.store,
        ids,
        asset_class=asset_class,
        list_dates={iid: date(2015, 1, 1) for iid in ids},
        delist_dates=dict.fromkeys(ids, delist_on) if delist_on is not None else None,
    )
    bars = pl.DataFrame(
        {
            "instrument_id": ids,
            "trade_date": [as_of_day] * len(ids),
            "close": [10.0] * len(ids),
        }
    )
    if is_etf:
        write_etf_bars(fx.writer, bars)
    else:
        write_equity_bars(fx.writer, bars)

    version_id = fx.lake_market.version_id(dataset_key)
    frame = project_historical_universe_from_lake(
        lake_query=fx.lake_query,
        control_store=fx.store,
        clock=clock,
        asset_class=asset_class,
    )
    if not frame.is_empty():
        frame = frame.filter(pl.col("instrument_id").is_in(sorted(ids)))
    snapshot_id = lake_universe_snapshot_id(
        frame, as_of=clock.as_of_date, phase=clock.phase, version_id=version_id
    )
    consumed = sorted(_consumed_fields(request))
    fields = tuple(
        FieldRequirement(
            dataset_id=dataset_key,
            field="close",
            snapshot_id=version_id,
            consumer_field=name,
        )
        for name in consumed
    )
    bound = replace(
        request,
        universe_snapshot_id=snapshot_id,
        rotation_source_snapshot_ids=(version_id,),
        selection_source_snapshot_ids=(version_id,),
        data_fields=fields,
        data_from=as_of_day,
        data_to=as_of_day,
    )
    return fx, bound


def fail_lake_dataset(fx: LakeV2Fixture, dataset_key: str = "equity_daily") -> None:
    """Mark one Lake v2 dataset watermark as failed (simulating source withdrawal)."""
    wm = fx.store.get_watermark(dataset_key)
    assert wm is not None
    fx.store.record_ingestion_run(
        IngestionRunInput(
            wave=wm.wave,
            dataset_key=dataset_key,
            status="failed",
            source=wm.source,
            error_message="simulated lake dataset failure",
            update_watermark_status="failed",
        )
    )


def restore_lake_dataset(fx: LakeV2Fixture, dataset_key: str = "equity_daily") -> None:
    """Restore one Lake v2 dataset watermark to ready status."""
    wm = fx.store.get_watermark(dataset_key)
    assert wm is not None
    fx.store.record_ingestion_run(
        IngestionRunInput(
            wave=wm.wave,
            dataset_key=dataset_key,
            status="success",
            source=wm.source,
            update_watermark_status="ready",
        )
    )
