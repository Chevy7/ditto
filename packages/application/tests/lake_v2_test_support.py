"""Shared Lake v2 + QueryClock test fixture helpers for application/backend tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import IngestionRunInput, LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.reference import InstrumentMasterRow

_FRIDAY = 5


@dataclass(frozen=True, slots=True)
class LakeV2Fixture:
    """Self-contained temporary Tier 1 Lake + ReferenceStore + LakeCatalogStore."""

    root: Path
    lake_root: Path
    state_root: Path
    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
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
    reference_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    lake_query = LakeQueryService(cache=cache, reference_store=reference_store)
    lake_market = LakeMarketReader(
        lake_query=lake_query,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )
    return LakeV2Fixture(
        root=root,
        lake_root=lake_root,
        state_root=state_root,
        reference_store=reference_store,
        catalog_store=catalog_store,
        writer=writer,
        reader=reader,
        cache=cache,
        lake_query=lake_query,
        lake_market=lake_market,
    )


def seed_weekday_calendar(
    store: ReferenceStore,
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
    store: ReferenceStore,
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
                vendor_code=ts_code,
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


_DEFAULT_TICKER_EXPR = (
    (pl.col("instrument_id") % 1_000_000)
    .cast(pl.String)
    .str.zfill(6)
    .add(pl.lit(".SH"))
)

_EQUITY_BAR_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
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
    ("limit_source", pl.lit("exchange")),
    ("is_suspended", pl.lit(False)),
    ("adj_status", pl.lit("OK")),
)

_ETF_BAR_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
    ("open", pl.col("close")),
    ("high", pl.col("close")),
    ("low", pl.col("close")),
    ("pre_close", pl.col("close")),
    ("volume", pl.lit(10_000.0)),
    ("amount", pl.col("close") * 10_000.0),
    ("adj_factor", pl.lit(1.0)),
    ("up_limit", (pl.col("close") * 1.1).round(3)),
    ("down_limit", (pl.col("close") * 0.9).round(3)),
    ("limit_rule", pl.lit("etf_10pct")),
    ("limit_source", pl.lit("rule_fallback")),
    ("adj_status", pl.lit("OK")),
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
    """Fill optional ``eq_bar_daily`` columns and commit year-partitioned Parquet."""
    from ditto_data.lake.schemas import get_lake_schema

    df = frame.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    df = _apply_column_defaults(df, _EQUITY_BAR_DEFAULTS)
    schema_cols = [c for c in get_lake_schema("eq_bar_daily") if c in df.columns]
    _write_by_year(
        writer, "eq_bar_daily", df.select(schema_cols), "trade_date", partition_key
    )


def write_etf_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    partition_key: str | None = None,
) -> None:
    """Fill optional ``etf_bar_daily`` columns and commit yearly Parquet."""
    from ditto_data.lake.schemas import get_lake_schema

    df = frame.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    df = _apply_column_defaults(df, _ETF_BAR_DEFAULTS)
    bar_cols = [c for c in get_lake_schema("etf_bar_daily") if c in df.columns]
    _write_by_year(
        writer, "etf_bar_daily", df.select(bar_cols), "trade_date", partition_key
    )
    if any(c in frame.columns for c in ("unit_nav", "accum_nav", "fund_shares")):
        nav_exprs: list[pl.Expr] = [
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            (
                pl.col("available_date").cast(pl.Date)
                if "available_date" in frame.columns
                else (
                    pl.col("nav_available_date").cast(pl.Date)
                    if "nav_available_date" in frame.columns
                    else (pl.col("trade_date").cast(pl.Date) + pl.duration(days=1))
                )
            ).alias("available_date"),
            (
                pl.col("unit_nav").cast(pl.Float64)
                if "unit_nav" in frame.columns
                else pl.lit(None, dtype=pl.Float64)
            ).alias("unit_nav"),
            (
                pl.col("accum_nav").cast(pl.Float64)
                if "accum_nav" in frame.columns
                else pl.lit(None, dtype=pl.Float64)
            ).alias("accum_nav"),
            (
                pl.col("fund_shares").cast(pl.Float64)
                if "fund_shares" in frame.columns
                else pl.lit(None, dtype=pl.Float64)
            ).alias("fund_shares"),
            (
                pl.col("share_available_date").cast(pl.Date)
                if "share_available_date" in frame.columns
                else (pl.col("trade_date").cast(pl.Date) + pl.duration(days=1))
            ).alias("share_available_date"),
        ]
        nav_df = frame.select(nav_exprs)
        _write_by_year(writer, "etf_nav_daily", nav_df, "trade_date", partition_key)


def write_index_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    partition_key: str | None = None,
    reference_store: ReferenceStore | None = None,
) -> None:
    """Fill optional ``idx_bar_daily`` columns and commit year-partitioned Parquet."""
    from ditto_data.lake.schemas import get_lake_schema

    df = frame.with_columns(
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    if "instrument_id" not in df.columns and "index_code" in df.columns:
        code_map: dict[str, int] = {}
        if reference_store is not None:
            for code in df.get_column("index_code").drop_nulls().unique().to_list():
                iid = reference_store.resolve_instrument_id(str(code))
                if iid is not None:
                    code_map[str(code)] = int(iid)
        df = df.with_columns(
            pl.col("index_code")
            .cast(pl.String)
            .replace_strict(code_map, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        ).filter(pl.col("instrument_id").is_not_null())
    else:
        df = df.with_columns(pl.col("instrument_id").cast(pl.Int64))
    defaults: list[pl.Expr] = []
    for col in ("open", "high", "low", "pre_close"):
        if col not in df.columns:
            defaults.append(pl.col("close").alias(col))
    if "volume" not in df.columns:
        defaults.append(pl.lit(100_000.0).alias("volume"))
    if "amount" not in df.columns:
        defaults.append((pl.col("close") * 100_000.0).alias("amount"))
    if "change_rate" not in df.columns:
        defaults.append(pl.lit(0.0).alias("change_rate"))
    if defaults and df.height > 0:
        df = df.with_columns(defaults)
    schema_cols = [c for c in get_lake_schema("idx_bar_daily") if c in df.columns]
    _write_by_year(
        writer, "idx_bar_daily", df.select(schema_cols), "trade_date", partition_key
    )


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


def fail_lake_dataset(fx: LakeV2Fixture, dataset_key: str = "eq_bar_daily") -> None:
    """Mark one Lake v2 dataset watermark as failed (simulating source withdrawal)."""
    wm = fx.catalog_store.get_watermark(dataset_key)
    assert wm is not None
    fx.catalog_store.record_ingestion_run(
        IngestionRunInput(
            wave=wm.wave,
            dataset_key=dataset_key,
            status="failed",
            source=wm.source,
            error_message="simulated lake dataset failure",
            update_watermark_status="failed",
        )
    )


def restore_lake_dataset(fx: LakeV2Fixture, dataset_key: str = "eq_bar_daily") -> None:
    """Restore one Lake v2 dataset watermark to ready status."""
    wm = fx.catalog_store.get_watermark(dataset_key)
    assert wm is not None
    fx.catalog_store.record_ingestion_run(
        IngestionRunInput(
            wave=wm.wave,
            dataset_key=dataset_key,
            status="success",
            source=wm.source,
            update_watermark_status="ready",
        )
    )
