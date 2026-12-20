"""Shared Lake v2 test helpers for E2E market fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import (
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.market_service import MarketService
from ditto_kernel.reference import InstrumentMasterRow


@dataclass(frozen=True, slots=True)
class E2ELakeEnv:
    """Isolated Tier 1 Parquet Lake + ReferenceStore + LakeCatalogStore for E2E tests."""

    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    writer: LakePartitionWriter
    reader: LakePartitionReader
    query: LakeQueryService
    market_service: MarketService


def build_e2e_lake(root: Path) -> E2ELakeEnv:
    """Create an isolated Lake v2 environment rooted under ``root``."""
    state_root = root / "state"
    reference_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=root / "lake", catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=root / "lake")
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    query = LakeQueryService(cache=cache, reference_store=reference_store)
    market_service = MarketService(lake_query=query, catalog_store=catalog_store)
    return E2ELakeEnv(
        reference_store=reference_store,
        catalog_store=catalog_store,
        writer=writer,
        reader=reader,
        query=query,
        market_service=market_service,
    )


def seed_open_calendar(store: ReferenceStore, start: date, end: date) -> None:
    """Seed daily calendar entries for ``[start, end]`` (all days open for synthetic dates)."""
    days = pl.date_range(start, end, interval="1d", eager=True).to_list()
    store.upsert_trading_calendar("SSE", [(day, True) for day in days])


def seed_equity_instruments(
    store: ReferenceStore,
    instrument_ids: list[int],
    *,
    list_date: date = date(2015, 1, 1),
) -> None:
    """Register synthetic A-share instruments in ``ReferenceStore``."""
    rows = [
        InstrumentMasterRow(
            instrument_id=iid,
            ts_code=f"{iid % 1_000_000:06d}.SH",
            ticker=f"{iid % 1_000_000:06d}",
            name=f"E2E Stock {iid}",
            asset_class="stock",
            exchange="SSE",
            list_date=list_date,
            is_active=True,
        )
        for iid in instrument_ids
    ]
    store.upsert_instruments(rows)


_EQUITY_BAR_DEFAULT_EXPRS: tuple[tuple[str, pl.Expr], ...] = (
    (
        "ticker",
        pl.col("instrument_id").map_elements(
            lambda v: f"{int(v) % 1_000_000:06d}.SH", return_dtype=pl.String
        ),
    ),
    ("open", pl.col("close")),
    ("high", pl.col("close")),
    ("low", pl.col("close")),
    ("pre_close", pl.col("close")),
    ("volume", pl.lit(1_000_000.0)),
    ("amount", pl.col("close") * 1_000_000.0),
    ("adj_factor", pl.lit(1.0)),
    ("adj_status", pl.lit("OK")),
    ("up_limit", pl.lit(None, dtype=pl.Float64)),
    ("down_limit", pl.lit(None, dtype=pl.Float64)),
    ("is_st", pl.lit(False)),
    ("is_suspended", pl.lit(False)),
    ("is_limit_up", pl.lit(False)),
    ("is_limit_down", pl.lit(False)),
    ("is_one_word_limit", pl.lit(False)),
    ("board", pl.lit("main")),
    ("limit_rule", pl.lit("10%")),
    ("source", pl.lit("e2e_fixture")),
)


def normalize_equity_bars(frame: pl.DataFrame) -> pl.DataFrame:
    """Fill optional Lake v2 ``eq_bars_daily`` columns for synthetic E2E frames."""
    df = frame.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    existing = set(df.columns)
    additions = [
        expr.alias(name)
        for name, expr in _EQUITY_BAR_DEFAULT_EXPRS
        if name not in existing
    ]
    return df.with_columns(additions) if additions else df


def write_e2e_equity_bars(
    writer: LakePartitionWriter,
    frame: pl.DataFrame,
    *,
    year: int,
    merge_existing: bool = False,
) -> LakeWriteReceipt:
    """Normalize and atomically commit one year partition of ``eq_bars_daily``."""
    return writer.write_partition(
        "eq_bars_daily",
        normalize_equity_bars(frame),
        partition_key=str(year),
        options=LakeWriteOptions(source="e2e_fixture", merge_existing=merge_existing),
    )
