"""Publish deterministic account valuation inputs in isolated Lake v2 fixture stores."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader, lake_version_id
from ditto_kernel.reference import InstrumentMasterRow

_FRIDAY = 5


def open_fixture_lake_market(root: Path) -> LakeMarketReader:
    """Open a read-only LakeMarketReader over an isolated fixture root."""
    reference_store = ReferenceStore(root)
    catalog_store = LakeCatalogStore(root)
    reader = LakePartitionReader(root / "lake")
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    lake_query = LakeQueryService(cache=cache, reference_store=reference_store)
    return LakeMarketReader(
        lake_query=lake_query,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )


_CANONICAL_EQUITY_COLUMNS: tuple[str, ...] = (
    "instrument_id",
    "ticker",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "adj_factor",
    "up_limit",
    "down_limit",
    "limit_rule",
    "board",
    "is_suspended",
    "is_st",
    "is_limit_up",
    "is_limit_down",
    "is_one_word_limit",
    "adj_status",
    "source",
)

_EQUITY_DEFAULT_EXPRS: tuple[tuple[str, pl.Expr], ...] = (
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
    ("adj_status", pl.lit("OK")),
    ("source", pl.lit("fixture")),
)


def _normalize_fixture_bars(payload: pl.DataFrame) -> pl.DataFrame:
    frame = payload.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("close").cast(pl.Float64),
    )
    existing = set(frame.columns)
    defaults: list[pl.Expr] = []
    if "ticker" not in existing:
        ts_expr = (
            pl.col("source_ticker").cast(pl.String)
            if "source_ticker" in existing
            else pl.col("ts_code").cast(pl.String)
            if "ts_code" in existing
            else (pl.col("instrument_id") % 1_000_000)
            .cast(pl.String)
            .str.zfill(6)
            .add(pl.lit(".SH"))
        )
        defaults.append(ts_expr.alias("ticker"))
    defaults.extend(
        expr.alias(name) for name, expr in _EQUITY_DEFAULT_EXPRS if name not in existing
    )
    if defaults and frame.height > 0:
        frame = frame.with_columns(defaults)
    keep_cols = [col for col in _CANONICAL_EQUITY_COLUMNS if col in frame.columns]
    return frame.select(keep_cols)


def _build_fixture_instruments(clean: pl.DataFrame) -> list[InstrumentMasterRow]:
    instruments: list[InstrumentMasterRow] = []
    used_codes: set[str] = set()
    rows = (
        clean.select("instrument_id", "ticker")
        .unique(subset=["instrument_id"], keep="last")
        .sort("instrument_id")
        .iter_rows(named=True)
    )
    for row in rows:
        iid = int(row["instrument_id"])
        candidate = str(row["ticker"])
        if candidate in used_codes:
            candidate = f"{iid % 1_000_000:06d}.SH"
        used_codes.add(candidate)
        instruments.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=candidate,
                ticker=candidate.split(".")[0],
                name=f"Fixture {iid}",
                asset_class="stock",
                exchange="SSE",
                list_date=date(2010, 1, 1),
                delist_date=None,
                is_active=True,
            )
        )
    return instruments


def publish_fixture_prices(
    root: Path, payload: pl.DataFrame, source_id: str, cutoff: datetime
) -> str:
    """Seed isolated Lake v2 bars, instrument master, and calendar."""
    _ = (source_id, cutoff)
    reference_store = ReferenceStore(root)
    catalog_store = LakeCatalogStore(root)
    writer = LakePartitionWriter(lake_root=root / "lake", catalog_store=catalog_store)
    clean = _normalize_fixture_bars(payload)

    start = date.fromisoformat(str(clean["trade_date"].min()))
    end = date.fromisoformat(str(clean["trade_date"].max()))
    cal_days = pl.date_range(start, end, eager=True).to_list()
    reference_store.upsert_trading_calendar(
        "SSE",
        [(day, day.isoweekday() <= _FRIDAY) for day in cal_days],
    )

    instruments = _build_fixture_instruments(clean)
    if instruments:
        reference_store.upsert_instruments(instruments)

    years = sorted({int(d.year) for d in clean["trade_date"].to_list()})
    for year in years:
        part = clean.filter(pl.col("trade_date").dt.year() == year)
        writer.write_partition("eq_bars_daily", part, partition_key=str(year))

    return lake_version_id(catalog_store, "eq_bars_daily")
