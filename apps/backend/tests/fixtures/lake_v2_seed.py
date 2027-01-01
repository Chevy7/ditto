"""Lake v2 seeding helpers shared by isolated Playwright system fixtures."""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.intervals import build_security_status_intervals
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


@dataclass(frozen=True)
class InstrumentRegistration:
    """Test-fixture instrument seed specification for Lake v2 reference seeding."""

    source_ticker: str
    ticker: str
    name: str
    exchange: str
    asset_class: str
    list_date: str
    delist_date: str | None = None
    board: str | None = None


_AssetLiteral = Literal["stock", "etf", "index", "futures"]

_EQUITY_OVERLAYS = frozenset({"adj_factor", "stock_status", "stock_limit"})
_ETF_OVERLAYS = frozenset({"fund_adj", "etf_nav", "etf_limit"})
_FINANCIAL_STMTS = {
    "income_statement": "income",
    "balance_sheet": "balance",
    "cash_flow": "cashflow",
}
_MARGIN_DATASETS = frozenset(
    {
        "margin_trading",
        "pledge_ratio",
        "smart_pledge_margin",
        "eq_margin_daily",
        "corp_equity_pledge_weekly",
    }
)
_EQUITY_OVERLAY_COLS = (
    "adj_factor",
    "is_suspended",
    "up_limit",
    "down_limit",
)
_ETF_OVERLAY_COLS = (
    "adj_factor",
    "up_limit",
    "down_limit",
)


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    return date.fromisoformat(text[:10]) if text else None


def _asset_literal(raw: str) -> _AssetLiteral:
    lower = raw.lower()
    if lower == "etf":
        return "etf"
    if lower == "index":
        return "index"
    if lower == "futures":
        return "futures"
    return "stock"


def _infer_board(ts_code: str, asset_class: str, explicit: str | None) -> str | None:
    if explicit is not None:
        return explicit
    if asset_class != "stock":
        return None
    if ts_code.startswith("688"):
        return "star"
    if ts_code.startswith(("300", "301")):
        return "chinext"
    if ts_code.endswith(".BJ"):
        return "bse"
    return "main"


def _ref_store(state_root: Path) -> ReferenceStore:
    return ReferenceStore(state_root)


def _cat_store(state_root: Path) -> LakeCatalogStore:
    return LakeCatalogStore(state_root)


def _writer(state_root: Path, catalog_store: LakeCatalogStore) -> LakePartitionWriter:
    return LakePartitionWriter(
        lake_root=state_root / "lake", catalog_store=catalog_store
    )


def _reader(state_root: Path) -> LakePartitionReader:
    return LakePartitionReader(lake_root=state_root / "lake")


def _meta_dir(state_root: Path) -> Path:
    path = state_root / "fixture_meta"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_fixture_meta(state_root: Path, name: str) -> pl.DataFrame | None:
    """Read an auxiliary fixture-only metadata frame if present."""
    path = state_root / "fixture_meta" / f"{name}.parquet"
    if not path.is_file():
        return None
    return pl.read_parquet(path)


def _save_fixture_meta(
    state_root: Path,
    name: str,
    frame: pl.DataFrame,
    *,
    key_cols: tuple[str, ...] | None = None,
    replace_by_col: str | None = None,
    merge: bool = True,
) -> None:
    path = _meta_dir(state_root) / f"{name}.parquet"
    incoming = frame
    if merge and path.is_file():
        existing = pl.read_parquet(path)
        if not existing.is_empty():
            if replace_by_col is not None and replace_by_col in incoming.columns:
                keys = (
                    incoming.get_column(replace_by_col).drop_nulls().unique().to_list()
                )
                if keys and replace_by_col in existing.columns:
                    existing = existing.filter(~pl.col(replace_by_col).is_in(keys))
                incoming = pl.concat([existing, incoming], how="diagonal_relaxed")
            elif not incoming.is_empty():
                incoming = pl.concat([existing, incoming], how="diagonal_relaxed")
            else:
                incoming = existing
    if key_cols and not incoming.is_empty():
        present_keys = [col for col in key_cols if col in incoming.columns]
        if present_keys:
            incoming = incoming.unique(subset=present_keys, keep="last").sort(
                present_keys
            )
    incoming.write_parquet(path)


def _record_retained_period(
    state_root: Path, dataset: str, period: tuple[str, str] | None
) -> None:
    if period is None:
        return
    start_d = _parse_date(period[0])
    end_d = _parse_date(period[1])
    if start_d is None or end_d is None:
        return
    row = pl.DataFrame(
        {
            "dataset": [dataset],
            "period_start": [start_d],
            "period_end": [end_d],
        }
    )
    _save_fixture_meta(
        state_root,
        "retained_periods",
        row,
        key_cols=("dataset", "period_start", "period_end"),
        merge=True,
    )


def register_fixture_instrument(
    state_root: Path,
    instrument_id: int,
    reg: InstrumentRegistration,
    *,
    etf_category: str | None = None,
    settlement_cycle: int | None = None,
    limit_pct: float | None = None,
    nav_lag_days: int | None = None,
) -> None:
    """Register one fixture instrument in ``ReferenceStore``."""
    asset = _asset_literal(reg.asset_class)
    row = InstrumentMasterRow(
        instrument_id=int(instrument_id),
        vendor_code=reg.source_ticker,
        ticker=reg.ticker,
        name=reg.name,
        asset_class=asset,
        exchange=reg.exchange,
        board=_infer_board(reg.source_ticker, asset, reg.board),
        list_date=_parse_date(reg.list_date),
        delist_date=_parse_date(reg.delist_date),
        is_active=reg.delist_date is None,
        etf_category=etf_category or ("broad_index" if asset == "etf" else None),
        settlement_cycle=(
            settlement_cycle
            if settlement_cycle is not None
            else (1 if asset == "etf" else None)
        ),
        price_limit_rate=(
            limit_pct if limit_pct is not None else (0.10 if asset == "etf" else None)
        ),
        nav_lag_days=(
            nav_lag_days
            if nav_lag_days is not None
            else (0 if asset == "etf" else None)
        ),
    )
    _ref_store(state_root).upsert_instruments([row])


def upsert_fixture_calendar(state_root: Path, calendar_df: pl.DataFrame) -> None:
    """Write ``(trade_date, is_open)`` rows to Tier 2 ``trading_calendar``."""
    if calendar_df.is_empty():
        return
    rows: list[tuple[date, bool]] = []
    for row in calendar_df.to_dicts():
        day = _parse_date(row.get("trade_date"))
        if day is not None:
            rows.append((day, bool(row.get("is_open", True))))
    if rows:
        _ref_store(state_root).upsert_trading_calendar("SSE", rows)


def _ensure_calendar_covers(state_root: Path, start: date, end: date) -> None:
    """Fill missing weekday calendar rows in ``[start, end]`` without overwriting."""
    if end < start:
        return
    store = _ref_store(state_root)
    existing_rows = store.list_calendar_range(start, end, exchange="SSE")
    existing_dates = {
        date.fromisoformat(str(row["trade_date"])) for row in existing_rows
    }
    missing: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        if cur not in existing_dates:
            missing.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    if missing:
        store.upsert_trading_calendar("SSE", missing)


def lake_version_id(state_root: Path, dataset_key: str) -> str:
    """Return the current Lake v2 generation id for ``dataset_key``."""
    store = _cat_store(state_root)
    wm = store.get_watermark(dataset_key)
    gen = max(
        store.latest_generation_id(dataset_key), wm.lake_generation_id if wm else 0
    )
    return f"lake:{dataset_key}:gen-{max(gen, 1)}"


def record_fixture_watermark(
    state_root: Path,
    dataset_key: str,
    latest_business_date: date,
    *,
    row_count: int = 1,
) -> None:
    """Record a healthy Tier 2 watermark for ``dataset_key``."""
    store = _cat_store(state_root)
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key=dataset_key,
            partition_key="all",
            wave="fixture",
            latest_business_date=latest_business_date,
            row_count=row_count,
            checksum_sha256="fixture:" + dataset_key,
            status="ready",
        )
    )


def bump_fixture_dataset_generation(
    state_root: Path,
    dataset_key: str,
    *,
    tag: str = "prepare",
) -> str:
    """Advance ``dataset_key``'s monotonic ``lake_generation_id`` cleanly."""
    store = _cat_store(state_root)
    wm = store.get_watermark(dataset_key)
    latest_d = wm.latest_business_date if wm is not None else None
    row_count = wm.row_count if wm is not None else 0
    wave = wm.wave if wm is not None else "fixture"
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key=dataset_key,
            partition_key="all",
            wave=wave,
            latest_business_date=latest_d,
            row_count=row_count,
            checksum_sha256=f"fixture:{dataset_key}:{tag}",
            status="ready",
        )
    )
    return lake_version_id(state_root, dataset_key)


def _infer_watermark_date(
    ref_store: ReferenceStore, cat_store: LakeCatalogStore
) -> date:
    """Resolve an honest latest business date from seeded store state."""
    candidates: list[date] = []
    _, cal_max = ref_store.calendar_bounds()
    if cal_max is not None:
        candidates.append(cal_max)
    for wm in cat_store.list_watermarks():
        if wm.latest_business_date is not None:
            candidates.append(wm.latest_business_date)
    return max(candidates) if candidates else date.today()


def _ensure_date_col(frame: pl.DataFrame, col: str) -> pl.DataFrame:
    if col not in frame.columns:
        return frame
    dtype = frame.schema[col]
    if dtype == pl.Date:
        return frame
    if dtype == pl.String:
        return frame.with_columns(pl.col(col).str.slice(0, 10).str.to_date())
    return frame.with_columns(pl.col(col).cast(pl.Date))


def _attach_identity(frame: pl.DataFrame, store: ReferenceStore) -> pl.DataFrame:
    if frame.is_empty():
        return frame
    if "source_ticker" in frame.columns and "ticker" not in frame.columns:
        frame = frame.with_columns(pl.col("source_ticker").alias("ticker"))
    elif "ts_code" in frame.columns and "ticker" not in frame.columns:
        frame = frame.with_columns(pl.col("ts_code").alias("ticker"))
    instruments = store.list_instruments()
    code_to_id = {row.vendor_code: row.instrument_id for row in instruments}
    id_to_code = {row.instrument_id: row.vendor_code for row in instruments}
    if "instrument_id" not in frame.columns and "ticker" in frame.columns:
        frame = frame.with_columns(
            pl.col("ticker")
            .replace_strict(code_to_id, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        ).filter(pl.col("instrument_id").is_not_null())
    if "ticker" not in frame.columns and "instrument_id" in frame.columns:
        frame = frame.with_columns(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(id_to_code, default="", return_dtype=pl.String)
            .alias("ticker")
        )
    return frame


def _align_to_schema(dataset_key: str, frame: pl.DataFrame) -> pl.DataFrame:
    schema = get_lake_schema(dataset_key)
    if frame.is_empty():
        return empty_lake_frame(dataset_key)
    exprs: list[pl.Expr] = []
    for col, dtype in schema.items():
        if col in frame.columns:
            if dtype == pl.Date and frame.schema[col] == pl.String:
                exprs.append(pl.col(col).str.slice(0, 10).str.to_date().alias(col))
            else:
                exprs.append(pl.col(col).cast(dtype).alias(col))
        else:
            exprs.append(pl.lit(None, dtype=dtype).alias(col))
    return frame.select(exprs)


def _apply_saved_overlays_to_incoming(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    explicit_cols: set[str],
) -> pl.DataFrame:
    """Re-apply any previously stored overlay metadata onto newly written bars."""
    if frame.is_empty() or "instrument_id" not in frame.columns:
        return frame
    if dataset_key == "eq_bar_daily":
        sources: tuple[tuple[str, tuple[str, ...]], ...] = (
            ("adj_factor", ("adj_factor",)),
            ("stock_status", ("is_suspended",)),
            ("stock_limit", ("up_limit", "down_limit")),
        )
    elif dataset_key == "etf_bar_daily":
        sources = (("fund_adj", ("adj_factor",)),)
    else:
        return frame

    out = frame
    for meta_name, cols in sources:
        needed = [c for c in cols if c not in explicit_cols]
        if not needed:
            continue
        meta = read_fixture_meta(state_root, meta_name)
        if meta is None or meta.is_empty():
            continue
        available = [c for c in needed if c in meta.columns]
        if not available or "instrument_id" not in meta.columns:
            continue
        slim = meta.select(["instrument_id", "trade_date", *available]).unique(
            subset=["instrument_id", "trade_date"], keep="last"
        )
        joined = out.join(
            slim,
            on=["instrument_id", "trade_date"],
            how="left",
            suffix="__saved",
        )
        exprs = [
            pl.coalesce(pl.col(f"{c}__saved"), pl.col(c)).alias(c) for c in available
        ]
        drop_cols = [c for c in joined.columns if c.endswith("__saved")]
        out = joined.with_columns(exprs).drop(drop_cols)
    return out


def _preserve_existing_overlays(
    existing: pl.DataFrame,
    incoming: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    preserve_cols: tuple[str, ...],
) -> pl.DataFrame:
    """Keep existing overlay values on matching keys when defaulted in incoming."""
    cols = [c for c in preserve_cols if c in existing.columns and c in incoming.columns]
    if not cols or existing.is_empty() or incoming.is_empty():
        return incoming
    prior = existing.select([*key_cols, *cols]).unique(
        subset=list(key_cols), keep="last"
    )
    joined = incoming.join(prior, on=list(key_cols), how="left", suffix="__prev")
    exprs = [pl.coalesce(pl.col(f"{c}__prev"), pl.col(c)).alias(c) for c in cols]
    drop_cols = [c for c in joined.columns if c.endswith("__prev")]
    return joined.with_columns(exprs).drop(drop_cols)


def _merge_and_write_yearly(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    date_col: str = "trade_date",
    merge: bool = True,
    preserve_overlay_cols: tuple[str, ...] = (),
) -> str:
    store = _cat_store(state_root)
    writer = _writer(state_root, store)
    reader = _reader(state_root)
    aligned = _align_to_schema(dataset_key, frame)
    if aligned.is_empty():
        return lake_version_id(state_root, dataset_key)
    years = sorted(
        {int(y) for y in aligned.get_column(date_col).dt.year().drop_nulls().to_list()}
    )
    for year in years:
        part = aligned.filter(pl.col(date_col).dt.year() == year).unique(
            subset=list(key_cols), keep="last"
        )
        if merge:
            existing = reader.read_partition(dataset_key, partition_key=str(year))
            if existing is not None and not existing.is_empty():
                if preserve_overlay_cols:
                    part = _preserve_existing_overlays(
                        existing,
                        part,
                        key_cols=key_cols,
                        preserve_cols=preserve_overlay_cols,
                    )
                part = pl.concat([existing, part], how="vertical_relaxed").unique(
                    subset=list(key_cols), keep="last"
                )
        part = part.sort(list(key_cols))
        writer.write_partition(
            dataset_key,
            part,
            partition_key=str(year),
            options=LakeWriteOptions(allow_historical_rewrite=True),
        )
    return lake_version_id(state_root, dataset_key)


def _merge_and_write_all(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    merge: bool = True,
) -> str:
    store = _cat_store(state_root)
    writer = _writer(state_root, store)
    reader = _reader(state_root)
    aligned = _align_to_schema(dataset_key, frame)
    all_partition = "all"
    if not aligned.is_empty():
        aligned = aligned.unique(subset=list(key_cols), keep="last")
    if merge:
        existing = reader.read_partition(dataset_key, partition_key=all_partition)
        if existing is not None and not existing.is_empty():
            aligned = pl.concat([existing, aligned], how="vertical_relaxed").unique(
                subset=list(key_cols), keep="last"
            )
    if not aligned.is_empty():
        aligned = aligned.sort(list(key_cols))
    writer.write_partition(
        dataset_key,
        aligned,
        partition_key=all_partition,
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )
    return lake_version_id(state_root, dataset_key)


def _overlay_yearly_columns(
    state_root: Path,
    dataset_key: str,
    overlay: pl.DataFrame,
    *,
    update_cols: tuple[str, ...],
) -> str:
    ref_store = _ref_store(state_root)
    cat_store = _cat_store(state_root)
    writer = _writer(state_root, cat_store)
    reader = _reader(state_root)
    overlay = _ensure_date_col(_attach_identity(overlay, ref_store), "trade_date")
    if overlay.is_empty() or "instrument_id" not in overlay.columns:
        return lake_version_id(state_root, dataset_key)
    keep = [
        "instrument_id",
        "trade_date",
        *[c for c in update_cols if c in overlay.columns],
    ]
    if len(keep) <= 2:
        return lake_version_id(state_root, dataset_key)
    slim = overlay.select(keep).unique(
        subset=["instrument_id", "trade_date"], keep="last"
    )
    years = sorted(
        {int(y) for y in slim.get_column("trade_date").dt.year().drop_nulls().to_list()}
    )
    for year in years:
        existing = reader.read_partition(dataset_key, partition_key=str(year))
        if existing is None or existing.is_empty():
            continue
        part_overlay = slim.filter(pl.col("trade_date").dt.year() == year)
        joined = existing.join(
            part_overlay,
            on=["instrument_id", "trade_date"],
            how="left",
            suffix="__ov",
        )
        exprs = [
            pl.coalesce(pl.col(f"{c}__ov"), pl.col(c)).alias(c)
            for c in update_cols
            if f"{c}__ov" in joined.columns
        ]
        drop_cols = [c for c in joined.columns if c.endswith("__ov")]
        updated = joined.with_columns(exprs).drop(drop_cols)
        writer.write_partition(
            dataset_key,
            _align_to_schema(dataset_key, updated),
            partition_key=str(year),
            options=LakeWriteOptions(allow_historical_rewrite=True),
        )
    return lake_version_id(state_root, dataset_key)


_EQUITY_STATIC_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
    ("adj_factor", pl.lit(1.0)),
    ("limit_rule", pl.lit("main_10pct")),
    ("limit_source", pl.lit("exchange")),
    ("is_suspended", pl.lit(False)),
    ("adj_status", pl.lit("OK")),
)


def _filter_unarrived_bars(df: pl.DataFrame) -> pl.DataFrame:
    """Exclude future-knowledge-date sentinel bars not yet knowable in Lake v2."""
    if (
        df.is_empty()
        or "knowledge_date" not in df.columns
        or "trade_date" not in df.columns
    ):
        return df
    with_kd = _ensure_date_col(df, "knowledge_date")
    return with_kd.filter(
        pl.col("knowledge_date").is_null()
        | (pl.col("knowledge_date") <= pl.col("trade_date") + pl.duration(days=365))
    )


def _normalize_equity_daily(frame: pl.DataFrame, store: ReferenceStore) -> pl.DataFrame:
    df = _filter_unarrived_bars(
        _ensure_date_col(_attach_identity(frame, store), "trade_date")
    )
    if df.is_empty():
        return df
    defaults: list[pl.Expr] = []
    if "board" not in df.columns:
        board_map = {
            row.instrument_id: (row.board or "main")
            for row in store.list_instruments(asset_class="stock")
        }
        defaults.append(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(board_map, default="main", return_dtype=pl.String)
            .alias("board")
        )
    defaults.extend(
        expr.alias(col)
        for col, expr in _EQUITY_STATIC_DEFAULTS
        if col not in df.columns
    )
    if "pre_close" not in df.columns and "close" in df.columns:
        defaults.append(pl.col("close").cast(pl.Float64).alias("pre_close"))
    if "up_limit" not in df.columns:
        if "limit_up" in df.columns:
            defaults.append(pl.col("limit_up").cast(pl.Float64).alias("up_limit"))
        elif "close" in df.columns:
            defaults.append(
                (pl.col("close").cast(pl.Float64) * 1.1).round(2).alias("up_limit")
            )
    if "down_limit" not in df.columns:
        if "limit_down" in df.columns:
            defaults.append(pl.col("limit_down").cast(pl.Float64).alias("down_limit"))
        elif "close" in df.columns:
            defaults.append(
                (pl.col("close").cast(pl.Float64) * 0.9).round(2).alias("down_limit")
            )
    return df.with_columns(defaults) if defaults else df


def _etf_master_maps(
    store: ReferenceStore,
) -> tuple[dict[int, str], dict[int, int], dict[int, float]]:
    etfs = store.list_instruments(asset_class="etf")
    cat_map = {row.instrument_id: (row.etf_category or "broad_index") for row in etfs}
    cycle_map = {
        row.instrument_id: (
            row.settlement_cycle if row.settlement_cycle is not None else 1
        )
        for row in etfs
    }
    limit_map = {
        row.instrument_id: (
            row.price_limit_rate if row.price_limit_rate is not None else 0.10
        )
        for row in etfs
    }
    return cat_map, cycle_map, limit_map


def _normalize_etf_daily(frame: pl.DataFrame, store: ReferenceStore) -> pl.DataFrame:
    df = _filter_unarrived_bars(
        _ensure_date_col(_attach_identity(frame, store), "trade_date")
    )
    if df.is_empty():
        return df
    cat_map, cycle_map, limit_map = _etf_master_maps(store)
    cols = set(df.columns)
    defaults: list[pl.Expr] = []
    if "etf_category" not in cols:
        defaults.append(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(cat_map, default="broad_index", return_dtype=pl.String)
            .alias("etf_category")
        )
    if "pre_close" not in cols and "close" in cols:
        defaults.append(pl.col("close").cast(pl.Float64).alias("pre_close"))
    if "adj_factor" not in cols:
        adj_expr = (
            pl.col("fund_adj").cast(pl.Float64) if "fund_adj" in cols else pl.lit(1.0)
        )
        defaults.append(adj_expr.alias("adj_factor"))
    if "fund_shares" not in cols and "fund_share" in cols:
        defaults.append(pl.col("fund_share").cast(pl.Float64).alias("fund_shares"))
    if "adj_status" not in cols:
        defaults.append(pl.lit("OK").alias("adj_status"))
    if "settlement_cycle" not in cols:
        defaults.append(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(cycle_map, default=1, return_dtype=pl.Int64)
            .alias("settlement_cycle")
        )
    if "price_limit_rate" not in cols:
        lim_expr = (
            pl.col("limit_pct").cast(pl.Float64)
            if "limit_pct" in cols
            else pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(limit_map, default=0.10, return_dtype=pl.Float64)
        )
        defaults.append(lim_expr.alias("price_limit_rate"))
    if "source" not in cols:
        defaults.append(pl.lit("tushare").alias("source"))
    return df.with_columns(defaults) if defaults else df


def _normalize_index_daily(frame: pl.DataFrame, store: ReferenceStore) -> pl.DataFrame:
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if df.is_empty():
        return df
    if "instrument_id" not in df.columns and "index_code" in df.columns:
        instruments = store.list_instruments()
        code_to_id = {row.vendor_code: row.instrument_id for row in instruments}
        df = df.with_columns(
            pl.col("index_code")
            .cast(pl.String)
            .replace_strict(code_to_id, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        ).filter(pl.col("instrument_id").is_not_null())
    if "change_rate" not in df.columns and "pct_change" in df.columns:
        df = df.with_columns(pl.col("pct_change").cast(pl.Float64).alias("change_rate"))
    return df


_VALUATION_RENAMES: tuple[tuple[str, str], ...] = (
    ("dv_ratio", "dividend_yield"),
    ("dv_ttm", "dividend_yield_ttm"),
    ("total_mv", "total_market_cap"),
    ("circ_mv", "float_market_cap"),
    ("free_share", "free_float_shares"),
    ("turnover_rate_f", "free_float_turnover_rate"),
)


def _normalize_equity_valuation(
    frame: pl.DataFrame, store: ReferenceStore
) -> pl.DataFrame:
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if df.is_empty():
        return df
    exprs = [
        pl.col(old).cast(pl.Float64).alias(new)
        for old, new in _VALUATION_RENAMES
        if old in df.columns and new not in df.columns
    ]
    return df.with_columns(exprs) if exprs else df


_FIN_FLOAT_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("total_revenue", ("revenue",)),
    ("operating_cost", ("oper_cost",)),
    ("operating_profit", ("operate_profit",)),
    ("net_profit_parent", ("n_income", "net_profit")),
    ("basic_eps", ("eps",)),
    ("rd_expense", ("rd_exp",)),
    ("total_liabilities", ("total_liab",)),
    ("parent_equity", ("total_hldr_eqy_exc_min_int", "total_equity", "net_assets")),
    ("operating_cash_flow", ("n_cashflow_act",)),
)


def _normalize_financial_raw(
    frame: pl.DataFrame, store: ReferenceStore, statement_type: str
) -> pl.DataFrame:
    df = _attach_identity(frame, store)
    if df.is_empty():
        return df
    for dst, sources in (
        ("period_end_date", ("end_date", "report_date")),
        ("ann_date", ("knowledge_date",)),
        ("first_ann_date", ("f_ann_date", "ann_date")),
        ("company_type", ("comp_type",)),
        ("period_type", ("end_type",)),
    ):
        if dst in df.columns:
            continue
        source_col = next((s for s in sources if s in df.columns), None)
        if source_col is not None:
            df = df.with_columns(pl.col(source_col).alias(dst))
    for col in ("period_end_date", "ann_date", "first_ann_date"):
        df = _ensure_date_col(df, col)
    extras: list[pl.Expr] = [
        expr.alias(col)
        for col, expr in (
            ("statement_type", pl.lit(statement_type)),
            ("report_type", pl.lit(1)),
            ("update_flag", pl.lit(0)),
        )
        if col not in df.columns
    ]
    for dst, sources in _FIN_FLOAT_ALIASES:
        if dst in df.columns:
            continue
        source_col = next((s for s in sources if s in df.columns), None)
        if source_col is not None:
            extras.append(pl.col(source_col).cast(pl.Float64).alias(dst))
    out = df.with_columns(extras) if extras else df
    if "available_date" not in out.columns:
        eff_dates = (
            out.select(pl.coalesce(["first_ann_date", "ann_date"]).alias("_d"))
            .get_column("_d")
            .to_list()
        )
        avail: list[date | None] = []
        for d in eff_dates:
            if not isinstance(d, date):
                avail.append(None)
                continue
            try:
                avail.append(store.first_trading_day_strictly_after(d))
            except LookupError:
                avail.append(d + timedelta(days=1))
        out = out.with_columns(pl.Series("available_date", avail, dtype=pl.Date))
    return out


def _build_causal_fixture_fina_indicator(
    raw: pl.DataFrame,
) -> tuple[pl.DataFrame | None, pl.DataFrame | None]:
    """Derive strictly causal ROE/margin/EPS fallbacks for single-period fixtures."""
    if raw.is_empty():
        return None, None
    ordered = raw.with_columns(
        pl.coalesce(["first_ann_date", "ann_date"]).alias("_eff_ann")
    ).filter(
        pl.col("instrument_id").is_not_null()
        & pl.col("period_end_date").is_not_null()
        & pl.col("_eff_ann").is_not_null()
    )
    if ordered.is_empty():
        return None, None

    ordered = ordered.sort(
        ["instrument_id", "period_end_date", "_eff_ann", "statement_type"]
    )
    # Carry forward fields strictly within the same (instrument_id, period_end_date) in
    # ascending announcement order so later disclosures never leak backward.
    state: dict[tuple[int, date], dict[str, float | None]] = {}
    grouped: dict[tuple[int, date, date], dict[str, object]] = {}
    for row in ordered.iter_rows(named=True):
        iid = int(row["instrument_id"])
        end_d = row["period_end_date"]
        eff_ann = row["_eff_ann"]
        ticker = str(row.get("ticker") or "")
        key = (iid, end_d)
        cur = state.setdefault(
            key,
            {
                "net_profit_parent": None,
                "total_revenue": None,
                "equity": None,
                "eps": None,
            },
        )
        for src, dst in (
            ("net_profit_parent", "net_profit_parent"),
            ("total_revenue", "total_revenue"),
            ("parent_equity", "equity"),
            ("basic_eps", "eps"),
        ):
            val = row.get(src)
            if isinstance(val, int | float):
                cur[dst] = float(val)
        n_inc = cur["net_profit_parent"]
        rev = cur["total_revenue"]
        eq = cur["equity"]
        eps_val = cur["eps"]
        roe_pct = (
            (n_inc / eq) * 100.0 if (n_inc is not None and eq and eq > 0.0) else None
        )
        margin_pct = (
            (n_inc / rev) * 100.0
            if (n_inc is not None and rev is not None and rev != 0.0)
            else None
        )
        grouped[(iid, end_d, eff_ann)] = {
            "instrument_id": iid,
            "ticker": ticker,
            "period_end_date": end_d,
            "first_ann_date": eff_ann,
            "ann_date": eff_ann,
            "report_type": 1,
            "update_flag": 0,
            "roe": roe_pct,
            "q_roe": roe_pct,
            "netprofit_margin": margin_pct,
            "eps": eps_val,
        }
    if not grouped:
        return None, None
    rows = [grouped[k] for k in sorted(grouped)]
    fina = pl.DataFrame(
        rows,
        schema={
            "instrument_id": pl.Int64,
            "ticker": pl.String,
            "period_end_date": pl.Date,
            "first_ann_date": pl.Date,
            "ann_date": pl.Date,
            "report_type": pl.Int64,
            "update_flag": pl.Int64,
            "roe": pl.Float64,
            "q_roe": pl.Float64,
            "netprofit_margin": pl.Float64,
            "eps": pl.Float64,
        },
    )
    eps_fallback = fina.select(
        "instrument_id", "period_end_date", "first_ann_date", "eps"
    )
    return fina, eps_fallback


def _calendar_date_bounds(frame: pl.DataFrame) -> tuple[date, date] | None:
    dates: list[date] = []
    for col in ("first_ann_date", "ann_date", "period_end_date"):
        if col not in frame.columns:
            continue
        series = frame.get_column(col).drop_nulls()
        if series.len() == 0:
            continue
        lo = _parse_date(series.min())
        hi = _parse_date(series.max())
        if lo is not None:
            dates.append(lo)
        if hi is not None:
            dates.append(hi)
    if not dates:
        return None
    return min(dates), max(dates)


def _rebuild_ttm(state_root: Path) -> None:
    ref_store = _ref_store(state_root)
    cat_store = _cat_store(state_root)
    reader = _reader(state_root)
    writer = _writer(state_root, cat_store)
    raw = reader.read_dataset("fin_statement_vintages")
    if raw is None or raw.is_empty():
        return
    bounds = _calendar_date_bounds(raw)
    if bounds is not None:
        _ensure_calendar_covers(
            state_root,
            bounds[0] - timedelta(days=30),
            bounds[1] + timedelta(days=365),
        )
    fina, eps_fallback = _build_causal_fixture_fina_indicator(raw)
    ttm = build_financial_ttm(
        raw,
        fina_indicator=fina,
        reference_store=ref_store,
        catalog_store=cat_store,
    ).frame
    if not ttm.is_empty() and eps_fallback is not None:
        ttm = (
            ttm.join(
                eps_fallback,
                on=["instrument_id", "period_end_date", "first_ann_date"],
                how="left",
            )
            .with_columns(
                pl.coalesce(["eps_q", "eps"]).alias("eps_q"),
            )
            .drop("eps")
        )
    if not ttm.is_empty():
        writer.write_partition("fin_metric_vintages", ttm, partition_key="all")


def reset_fixture_lake_dataset(state_root: Path, dataset_key: str) -> None:
    """Remove published Lake v2 partitions and watermark for ``dataset_key``."""
    lake_root = state_root / "lake"
    spec = get_lake_dataset_spec(dataset_key)
    if spec.partitioned_by_year:
        dataset_dir = spec.dataset_dir(lake_root)
        if dataset_dir.exists():
            shutil.rmtree(dataset_dir)
    else:
        part_path = spec.partition_path(lake_root, "all")
        if part_path.exists():
            part_path.unlink()
    store = _cat_store(state_root)
    conn = sqlite3.connect(store.db_path, timeout=30.0)
    try:
        conn.execute(
            "DELETE FROM dataset_watermark WHERE dataset_key = ?",
            (dataset_key,),
        )
        conn.commit()
    finally:
        conn.close()


def apply_fixture_overlays(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    explicit_cols: set[str] | None = None,
) -> pl.DataFrame:
    """Compose saved overlay metadata onto a primary bar frame in memory."""
    return _apply_saved_overlays_to_incoming(
        state_root,
        dataset_key,
        frame,
        explicit_cols=explicit_cols if explicit_cols is not None else set(),
    )


def _attach_corp_dividend_columns(df: pl.DataFrame) -> pl.DataFrame:
    exprs: list[pl.Expr] = []
    alias_specs: tuple[
        tuple[str, tuple[str, ...], pl.DataType | type[pl.DataType] | None], ...
    ] = (
        (
            "bonus_share_ratio",
            ("stk_bo_rate", "bonus_ratio", "stock_dividend_ratio"),
            pl.Float64,
        ),
        (
            "transfer_share_ratio",
            (
                "stk_co_rate",
                "capitalization_ratio",
                "transfer_ratio",
                "conversion_ratio",
            ),
            pl.Float64,
        ),
        ("base_shares", ("base_share",), pl.Float64),
        ("share_listing_date", ("listing_date", "div_listdate"), None),
        ("period_end_date", ("end_date",), None),
    )
    for dst, sources, dtype in alias_specs:
        if dst in df.columns:
            continue
        source_col = next((src for src in sources if src in df.columns), None)
        if source_col is not None:
            col_expr = pl.col(source_col)
            if dtype is not None:
                col_expr = col_expr.cast(dtype)
            exprs.append(col_expr.alias(dst))
    if "stage" not in df.columns:
        if "div_proc" in df.columns:
            exprs.append(
                pl.col("div_proc").cast(pl.String).fill_null("实施").alias("stage")
            )
        else:
            exprs.append(pl.lit("实施").alias("stage"))
    else:
        exprs.append(pl.col("stage").cast(pl.String).fill_null("实施").alias("stage"))
    if "imp_ann_date" not in df.columns:
        if "implementation_date" in df.columns:
            exprs.append(pl.col("implementation_date").alias("imp_ann_date"))
        elif "ann_date" in df.columns:
            exprs.append(pl.col("ann_date").alias("imp_ann_date"))
    return df.with_columns(exprs) if exprs else df


def _normalize_dividend(
    frame: pl.DataFrame, store: ReferenceStore, target: str
) -> pl.DataFrame:
    df = _attach_identity(frame, store)
    if df.is_empty():
        return df
    is_etf = target == "etf_dividend_events"
    alias_pairs: tuple[tuple[str, str], ...] = (
        ("knowledge_date", "ann_date"),
        ("ex_dividend_date", "ex_date"),
        (
            "gross_dividend_per_share",
            "cash_div_per_unit" if is_etf else "cash_div_per_share_pretax",
        ),
        (
            "div_cash" if is_etf else "cash_div_tax",
            "cash_div_per_unit" if is_etf else "cash_div_per_share_pretax",
        ),
        ("div_proc", "stage"),
    )
    if is_etf:
        alias_pairs = (
            *alias_pairs,
            ("earpay_date", "earnings_pay_date"),
            ("ear_distr", "distributable_earnings"),
            ("ear_amount", "distributed_amount"),
        )
    else:
        alias_pairs = (
            *alias_pairs,
            ("stock_dividend_ratio", "stock_div_per_share"),
            ("stk_div", "stock_div_per_share"),
        )
    for old, new in alias_pairs:
        if old in df.columns and new not in df.columns:
            df = df.with_columns(pl.col(old).alias(new))
    if not is_etf:
        df = _attach_corp_dividend_columns(df)
    for col in (
        "ann_date",
        "imp_ann_date",
        "ex_date",
        "period_end_date",
        "base_date",
        "record_date",
        "pay_date",
        "share_listing_date",
        "earnings_pay_date",
        "net_ex_date",
        "account_date",
    ):
        df = _ensure_date_col(df, col)
    return enrich_event_lifecycle_columns(
        target,
        df,
        reference_store=store,
    )


def _write_dividend(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    *,
    watermark_date: date | None = None,
    save_meta: bool = True,
) -> str:
    ref_store = _ref_store(state_root)
    cat_store = _cat_store(state_root)
    target = (
        "etf_dividend_events"
        if dataset in {"etf_dividend", "etf_dividend_events"}
        else "corp_dividend_events"
    )
    df = _normalize_dividend(frame, ref_store, target)
    if df.is_empty():
        wm_date = (
            watermark_date
            if watermark_date is not None
            else _infer_watermark_date(ref_store, cat_store)
        )
        record_fixture_watermark(state_root, target, wm_date, row_count=0)
        return lake_version_id(state_root, target)
    if save_meta:
        _save_fixture_meta(
            state_root,
            target,
            df,
            key_cols=("instrument_id", "ann_date", "ex_date"),
            merge=True,
        )
    return _merge_and_write_all(
        state_root,
        target,
        df,
        key_cols=("instrument_id", "ann_date", "ex_date"),
    )


_TRADING_TO_ETF_CATEGORY: dict[str, str] = {
    "bond": "bond",
    "gold": "gold_commodity",
    "cross_border": "cross_border_qdii",
    "money": "money_market",
    "commodity_futures": "gold_commodity",
}
_EQUITY_ETF_CATEGORIES: frozenset[str] = frozenset(
    {"broad_index", "broad_equity", "sector_theme", "dividend"}
)


def _resolve_etf_category(raw_cat: str | None, existing: str | None) -> str | None:
    if raw_cat is None:
        return existing
    if raw_cat == "equity":
        return existing if existing in _EQUITY_ETF_CATEGORIES else "broad_equity"
    return _TRADING_TO_ETF_CATEGORY.get(raw_cat, raw_cat)


def _apply_etf_reference(state_root: Path, frame: pl.DataFrame) -> str:
    if frame.is_empty():
        return lake_version_id(state_root, "etf_bar_daily")
    store = _ref_store(state_root)
    instruments = store.list_instruments()
    code_to_id = {row.vendor_code: row.instrument_id for row in instruments}
    id_to_code = {row.instrument_id: row.vendor_code for row in instruments}
    enriched = frame
    if "source_ticker" in enriched.columns and "ts_code" not in enriched.columns:
        enriched = enriched.with_columns(pl.col("source_ticker").alias("ts_code"))
    if "instrument_id" not in enriched.columns and "ts_code" in enriched.columns:
        enriched = enriched.with_columns(
            pl.col("ts_code")
            .replace_strict(code_to_id, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        )
    if "ts_code" not in enriched.columns and "instrument_id" in enriched.columns:
        enriched = enriched.with_columns(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(id_to_code, default=None, return_dtype=pl.String)
            .alias("ts_code")
        )
    if "source_ticker" not in enriched.columns and "ts_code" in enriched.columns:
        enriched = enriched.with_columns(pl.col("ts_code").alias("source_ticker"))
    if "source_snapshot_id" in enriched.columns:
        replace_col: str | None = "source_snapshot_id"
    elif "source_ticker" in enriched.columns:
        replace_col = "source_ticker"
    else:
        replace_col = None
    _save_fixture_meta(
        state_root,
        "etf_reference",
        enriched,
        replace_by_col=replace_col,
        merge=True,
    )
    by_code = {
        row.vendor_code: row for row in store.list_instruments(asset_class="etf")
    }
    updated: list[InstrumentMasterRow] = []
    ordered = (
        enriched.sort("effective_from")
        if "effective_from" in enriched.columns
        else enriched
    )
    if "source_ticker" in ordered.columns:
        for code, grp in ordered.filter(pl.col("source_ticker").is_not_null()).group_by(
            "source_ticker"
        ):
            ts_code = str(code[0])
            row = by_code.get(ts_code)
            if row is None:
                continue
            kv = {str(r["field"]): str(r["value"]) for r in grp.to_dicts()}
            cycle = (
                int(kv["settlement_cycle"])
                if "settlement_cycle" in kv
                else row.settlement_cycle
            )
            lim = (
                float(kv["price_limit_pct"])
                if "price_limit_pct" in kv
                else row.price_limit_rate
            )
            cat = _resolve_etf_category(kv.get("trading_category"), row.etf_category)
            updated.append(
                InstrumentMasterRow(
                    instrument_id=row.instrument_id,
                    vendor_code=row.vendor_code,
                    ticker=row.ticker,
                    name=row.name,
                    asset_class=row.asset_class,
                    exchange=row.exchange,
                    board=row.board,
                    list_date=row.list_date,
                    delist_date=row.delist_date,
                    is_active=row.is_active,
                    etf_category=cat,
                    settlement_cycle=cycle,
                    price_limit_rate=lim,
                    nav_lag_days=row.nav_lag_days,
                )
            )
    if updated:
        store.upsert_instruments(updated)
    return lake_version_id(state_root, "etf_bar_daily")


def _write_etf_share_conversions(state_root: Path, frame: pl.DataFrame) -> str:
    store = _ref_store(state_root)
    df = _attach_identity(frame, store)
    if not df.is_empty():
        if "effective_date" not in df.columns and "ex_date" in df.columns:
            df = df.with_columns(pl.col("ex_date").alias("effective_date"))
        if "ex_date" not in df.columns and "effective_date" in df.columns:
            df = df.with_columns(pl.col("effective_date").alias("ex_date"))
        if "announcement_date" not in df.columns and "ann_date" in df.columns:
            df = df.with_columns(pl.col("ann_date").alias("announcement_date"))
        if "ratio" not in df.columns and "split_ratio" in df.columns:
            df = df.with_columns(pl.col("split_ratio").cast(pl.Float64).alias("ratio"))
        for col in ("ex_date", "effective_date", "ann_date", "announcement_date"):
            df = _ensure_date_col(df, col)
        _save_fixture_meta(
            state_root,
            "etf_share_conversions",
            df,
            key_cols=("instrument_id", "effective_date"),
            merge=True,
        )
    return lake_version_id(state_root, "etf_bar_daily")


def _attach_fixture_available_date(
    df: pl.DataFrame, store: ReferenceStore, *, offset: int = 1
) -> pl.DataFrame:
    if (
        df.is_empty()
        or "available_date" in df.columns
        or "trade_date" not in df.columns
    ):
        return df
    days = df.get_column("trade_date").to_list()
    avail: list[date | None] = []
    for d in days:
        if not isinstance(d, date):
            avail.append(None)
            continue
        try:
            avail.append(
                store.first_trading_day_strictly_after(d)
                if offset == 1
                else store.offset_trading_days(d, offset)
            )
        except LookupError:
            avail.append(d + timedelta(days=offset))
    return df.with_columns(pl.Series("available_date", avail, dtype=pl.Date))


def _write_margin(state_root: Path, dataset: str, frame: pl.DataFrame) -> str:
    store = _ref_store(state_root)
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    is_pledge = dataset in {"pledge_ratio", "corp_equity_pledge_weekly"}
    target = "corp_equity_pledge_weekly" if is_pledge else "eq_margin_daily"
    if df.is_empty():
        return lake_version_id(state_root, target)
    if dataset == "smart_pledge_margin" and "record_type" in df.columns:
        margin_df = _attach_fixture_available_date(
            df.filter(pl.col("record_type") != "pledge"), store, offset=1
        )
        pledge_df = _attach_fixture_available_date(
            df.filter(pl.col("record_type") == "pledge"), store, offset=2
        )
        ver = lake_version_id(state_root, "eq_margin_daily")
        if not margin_df.is_empty():
            ver = _merge_and_write_yearly(
                state_root,
                "eq_margin_daily",
                margin_df,
                key_cols=("instrument_id", "trade_date"),
            )
        if not pledge_df.is_empty():
            ver = _merge_and_write_yearly(
                state_root,
                "corp_equity_pledge_weekly",
                pledge_df,
                key_cols=("instrument_id", "trade_date"),
            )
        return ver
    df = _attach_fixture_available_date(df, store, offset=2 if is_pledge else 1)
    return _merge_and_write_yearly(
        state_root,
        target,
        df,
        key_cols=("instrument_id", "trade_date"),
    )


def _attach_nav_available_date(df: pl.DataFrame, store: ReferenceStore) -> pl.DataFrame:
    """Set ``nav_available_date`` using ``nav_lag_days`` (0 -> ``trade_date``)."""
    if df.is_empty() or "trade_date" not in df.columns:
        return df
    lag_map = {
        row.instrument_id: int(row.nav_lag_days or 0)
        for row in store.list_instruments(asset_class="etf")
    }
    if "instrument_id" not in df.columns:
        return df.with_columns(pl.col("trade_date").alias("nav_available_date"))
    rows = df.to_dicts()
    avail_dates: list[date | None] = []
    for row in rows:
        td = _parse_date(row.get("trade_date"))
        iid = row.get("instrument_id")
        lag = lag_map.get(int(iid), 0) if isinstance(iid, int) else 0
        if td is None:
            avail_dates.append(None)
        elif lag > 0:
            avail_dates.append(td + timedelta(days=lag))
        else:
            avail_dates.append(td)
    return df.with_columns(pl.Series("nav_available_date", avail_dates, dtype=pl.Date))


def _save_overlay_meta(
    state_root: Path,
    name: str,
    df: pl.DataFrame,
    meta_cols: tuple[str, ...],
) -> None:
    if df.is_empty() or "instrument_id" not in df.columns:
        return
    keep = [c for c in meta_cols if c in df.columns]
    _save_fixture_meta(
        state_root,
        name,
        df.select(keep),
        key_cols=("instrument_id", "trade_date"),
        merge=True,
    )


def _prepare_overlay_frame(
    dataset: str, frame: pl.DataFrame, store: ReferenceStore
) -> tuple[str, pl.DataFrame, tuple[str, ...], tuple[str, ...]]:
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if dataset == "adj_factor":
        return (
            "eq_bar_daily",
            df,
            ("adj_factor",),
            ("instrument_id", "trade_date", "adj_factor"),
        )
    if dataset == "stock_status":
        return (
            "eq_bar_daily",
            df,
            ("is_suspended",),
            (
                "instrument_id",
                "ticker",
                "trade_date",
                "is_suspended",
                "is_st",
                "suspend_timing",
                "list_status",
            ),
        )
    if dataset == "stock_limit":
        if "limit_up" in df.columns and "up_limit" not in df.columns:
            df = df.with_columns(pl.col("limit_up").alias("up_limit"))
        if "limit_down" in df.columns and "down_limit" not in df.columns:
            df = df.with_columns(pl.col("limit_down").alias("down_limit"))
        return (
            "eq_bar_daily",
            df,
            ("up_limit", "down_limit"),
            ("instrument_id", "trade_date", "up_limit", "down_limit"),
        )
    if dataset == "fund_adj":
        if "fund_adj" in df.columns and "adj_factor" not in df.columns:
            df = df.with_columns(pl.col("fund_adj").alias("adj_factor"))
        return (
            "etf_bar_daily",
            df,
            ("adj_factor",),
            ("instrument_id", "trade_date", "adj_factor"),
        )
    if dataset == "etf_nav":
        if "available_date" not in df.columns and "trade_date" in df.columns:
            df = _attach_fixture_available_date(df, store, offset=1)
        cols = ("unit_nav", "accum_nav", "available_date")
        return ("etf_nav_daily", df, cols, ("instrument_id", "trade_date", *cols))
    if dataset == "etf_limit":
        if "limit_pct" in df.columns and "price_limit_rate" not in df.columns:
            df = df.with_columns(pl.col("limit_pct").alias("price_limit_rate"))
        return (
            "etf_bar_daily",
            df,
            ("up_limit", "down_limit"),
            ("instrument_id", "trade_date", "price_limit_rate"),
        )
    raise ValueError(f"Unknown fixture overlay dataset: {dataset!r}")


def _write_overlay(state_root: Path, dataset: str, frame: pl.DataFrame) -> str:
    store = _ref_store(state_root)
    target, df, update_cols, meta_cols = _prepare_overlay_frame(dataset, frame, store)
    _save_overlay_meta(state_root, dataset, df, meta_cols)
    if dataset == "etf_nav":
        return _merge_and_write_yearly(
            state_root,
            "etf_nav_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
        )
    if dataset == "stock_status" and "is_st" in df.columns and not df.is_empty():
        status_rows = df.select(
            "instrument_id",
            "trade_date",
            pl.col("is_st").fill_null(False).alias("is_st"),
        )
        if not status_rows.is_empty():
            intervals = build_security_status_intervals(status_rows)
            if not intervals.is_empty():
                _merge_and_write_all(
                    state_root,
                    "ref_security_status_intervals",
                    intervals,
                    key_cols=("instrument_id", "effective_from"),
                )
    return _overlay_yearly_columns(state_root, target, df, update_cols=update_cols)


def _write_primary_bars(
    state_root: Path, dataset: str, frame: pl.DataFrame, *, merge: bool
) -> str | None:
    if dataset in {"stock_daily", "equity_daily", "eq_bars_daily", "eq_bar_daily"}:
        explicit_cols = set(frame.columns)
        if "limit_up" in explicit_cols:
            explicit_cols.add("up_limit")
        if "limit_down" in explicit_cols:
            explicit_cols.add("down_limit")
        df = _normalize_equity_daily(frame, _ref_store(state_root))
        df = _apply_saved_overlays_to_incoming(
            state_root, "eq_bar_daily", df, explicit_cols=explicit_cols
        )
        preserve = tuple(c for c in _EQUITY_OVERLAY_COLS if c not in explicit_cols)
        return _merge_and_write_yearly(
            state_root,
            "eq_bar_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
            preserve_overlay_cols=preserve,
        )
    if dataset in {"etf_daily", "etf_bars_nav_daily", "etf_bar_daily"}:
        explicit_cols = set(frame.columns)
        if "fund_adj" in explicit_cols:
            explicit_cols.add("adj_factor")
        if "limit_pct" in explicit_cols:
            explicit_cols.add("price_limit_rate")
        df = _normalize_etf_daily(frame, _ref_store(state_root))
        df = _apply_saved_overlays_to_incoming(
            state_root, "etf_bar_daily", df, explicit_cols=explicit_cols
        )
        preserve = tuple(c for c in _ETF_OVERLAY_COLS if c not in explicit_cols)
        return _merge_and_write_yearly(
            state_root,
            "etf_bar_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
            preserve_overlay_cols=preserve,
        )
    if dataset in {"index_daily", "idx_bars_daily", "idx_bar_daily"}:
        df = _normalize_index_daily(frame, _ref_store(state_root))
        return _merge_and_write_yearly(
            state_root,
            "idx_bar_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
        )
    if dataset in {
        "stock_daily_basic",
        "equity_daily_basic",
        "eq_valuation_daily",
        "valuation",
    }:
        df = _normalize_equity_valuation(frame, _ref_store(state_root))
        return _merge_and_write_yearly(
            state_root,
            "eq_valuation_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
        )
    return None


def _write_financial_dataset(
    state_root: Path, dataset: str, frame: pl.DataFrame, *, merge: bool
) -> str:
    stmt = _FINANCIAL_STMTS.get(dataset, "income")
    df = _normalize_financial_raw(frame, _ref_store(state_root), stmt)
    bounds = _calendar_date_bounds(df)
    if bounds is not None:
        _ensure_calendar_covers(
            state_root,
            bounds[0] - timedelta(days=30),
            bounds[1] + timedelta(days=365),
        )
    ver = _merge_and_write_yearly(
        state_root,
        "fin_statement_vintages",
        df,
        key_cols=(
            "instrument_id",
            "period_end_date",
            "first_ann_date",
            "statement_type",
        ),
        date_col="first_ann_date",
        merge=merge,
    )
    _rebuild_ttm(state_root)
    return ver


def _refresh_etf_master_cols(
    frame: pl.DataFrame, store: ReferenceStore
) -> pl.DataFrame:
    if frame.is_empty() or "instrument_id" not in frame.columns:
        return frame
    etfs = store.list_instruments(asset_class="etf")
    cat_map = {row.instrument_id: (row.etf_category or "broad_index") for row in etfs}
    cycle_map = {
        row.instrument_id: (
            row.settlement_cycle if row.settlement_cycle is not None else 1
        )
        for row in etfs
    }
    limit_map = {
        row.instrument_id: (
            row.price_limit_rate if row.price_limit_rate is not None else 0.10
        )
        for row in etfs
    }
    return frame.with_columns(
        pl.col("instrument_id")
        .cast(pl.Int64)
        .replace_strict(cat_map, default="broad_index", return_dtype=pl.String)
        .alias("etf_category"),
        pl.col("instrument_id")
        .cast(pl.Int64)
        .replace_strict(cycle_map, default=1, return_dtype=pl.Int64)
        .alias("settlement_cycle"),
        pl.col("instrument_id")
        .cast(pl.Int64)
        .replace_strict(limit_map, default=0.10, return_dtype=pl.Float64)
        .alias("price_limit_rate"),
    )


def _stage_primary_dataset(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    store: ReferenceStore,
) -> bool:
    if dataset in {"stock_daily", "equity_daily", "eq_bars_daily", "eq_bar_daily"}:
        df = _normalize_equity_daily(frame, store)
        key_cols: tuple[str, ...] = ("instrument_id", "trade_date")
        meta_name = "staged_eq_bar_daily"
    elif dataset in {"etf_daily", "etf_bars_nav_daily", "etf_bar_daily"}:
        df = _normalize_etf_daily(frame, store)
        key_cols = ("instrument_id", "trade_date")
        meta_name = "staged_etf_bar_daily"
    elif dataset in {"index_daily", "idx_bars_daily", "idx_bar_daily"}:
        df = _normalize_index_daily(frame, store)
        key_cols = ("instrument_id", "trade_date")
        meta_name = "staged_idx_bar_daily"
    elif dataset in {
        "stock_daily_basic",
        "equity_daily_basic",
        "eq_valuation_daily",
        "valuation",
    }:
        df = _normalize_equity_valuation(frame, store)
        key_cols = ("instrument_id", "trade_date")
        meta_name = "staged_eq_valuation_daily"
    else:
        return False
    if not df.is_empty():
        _save_fixture_meta(state_root, meta_name, df, key_cols=key_cols, merge=True)
    return True


def _stage_secondary_dataset(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    store: ReferenceStore,
) -> bool:
    if dataset in _EQUITY_OVERLAYS or dataset in _ETF_OVERLAYS:
        _, df, _, meta_cols = _prepare_overlay_frame(dataset, frame, store)
        _save_overlay_meta(state_root, dataset, df, meta_cols)
        return True
    if dataset in {
        "dividend",
        "etf_dividend",
        "ref_dividend",
        "etf_dividend_events",
        "corp_dividend_events",
    }:
        target = (
            "etf_dividend_events"
            if dataset in {"etf_dividend", "etf_dividend_events"}
            else "corp_dividend_events"
        )
        df = _normalize_dividend(frame, store, target)
        if not df.is_empty():
            _save_fixture_meta(
                state_root,
                target,
                df,
                key_cols=("instrument_id", "ann_date", "ex_date"),
                merge=True,
            )
        return True
    if dataset in _FINANCIAL_STMTS or dataset in {
        "equity_financial_raw",
        "fin_statements_pit",
        "fin_statement_vintages",
    }:
        stmt = _FINANCIAL_STMTS.get(dataset, "income")
        df = _normalize_financial_raw(frame, store, stmt)
        if not df.is_empty():
            _save_fixture_meta(
                state_root,
                "staged_fin_statement_vintages",
                df,
                key_cols=(
                    "instrument_id",
                    "period_end_date",
                    "first_ann_date",
                    "statement_type",
                ),
                merge=True,
            )
        return True
    if dataset in _MARGIN_DATASETS:
        df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
        if not df.is_empty():
            is_pledge = dataset in {"pledge_ratio", "corp_equity_pledge_weekly"}
            meta_name = (
                "staged_corp_equity_pledge_weekly"
                if is_pledge
                else "staged_eq_margin_daily"
            )
            _save_fixture_meta(
                state_root,
                meta_name,
                df,
                key_cols=("instrument_id", "trade_date"),
                merge=True,
            )
        return True
    return False


def stage_fixture_dataset(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    *,
    period: tuple[str, str] | None = None,
) -> None:
    """Stage a fixture dataset without publishing canonical Lake v2 partitions."""
    _record_retained_period(state_root, dataset, period)
    if dataset == "calendar":
        upsert_fixture_calendar(state_root, frame)
        return
    store = _ref_store(state_root)
    if _stage_primary_dataset(state_root, dataset, frame, store):
        return
    if _stage_secondary_dataset(state_root, dataset, frame, store):
        return
    if dataset == "etf_reference":
        _apply_etf_reference(state_root, frame)
        return
    if dataset == "etf_share_conversions":
        _write_etf_share_conversions(state_root, frame)
        return
    raise ValueError(f"Unknown fixture dataset: {dataset!r}")


def _publish_staged_etf_nav(
    state_root: Path, member_ids: list[int], open_days: list[date]
) -> None:
    staged_nav = read_fixture_meta(state_root, "etf_nav")
    if staged_nav is None or staged_nav.is_empty():
        return
    nav_window = staged_nav.filter(
        pl.col("instrument_id").is_in(member_ids)
        & pl.col("trade_date").is_in(open_days)
    )
    if not nav_window.is_empty():
        _merge_and_write_yearly(
            state_root,
            "etf_nav_daily",
            nav_window,
            key_cols=("instrument_id", "trade_date"),
            merge=True,
        )


def publish_staged_history(
    state_root: Path,
    *,
    asset_class: Literal["stock", "etf"],
    member_ids: list[int],
    start_d: date,
    end_d: date,
    open_days: list[date],
) -> str:
    """Publish validated staged data for ``[start_d, end_d]`` into Lake v2."""
    _ensure_calendar_covers(
        state_root,
        start_d - timedelta(days=30),
        end_d + timedelta(days=60),
    )
    store = _ref_store(state_root)
    dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"
    staged_bars = read_fixture_meta(state_root, f"staged_{dataset_key}")
    if staged_bars is None or staged_bars.is_empty():
        raise ValueError(f"missing staged {dataset_key} bars for publish")
    bars = staged_bars.filter(
        pl.col("instrument_id").is_in(member_ids)
        & pl.col("trade_date").is_in(open_days)
    )
    if asset_class == "etf":
        bars = _refresh_etf_master_cols(bars, store)
    bars = apply_fixture_overlays(state_root, dataset_key, bars, explicit_cols=set())

    staged_index = read_fixture_meta(state_root, "staged_idx_bar_daily")
    if staged_index is not None and not staged_index.is_empty():
        idx_window = staged_index.filter(
            pl.col("trade_date").is_between(start_d, end_d)
        )
        if not idx_window.is_empty():
            _merge_and_write_yearly(
                state_root,
                "idx_bar_daily",
                idx_window,
                key_cols=("instrument_id", "trade_date"),
                merge=True,
            )

    div_key = "etf_dividend_events" if asset_class == "etf" else "corp_dividend_events"
    staged_div = read_fixture_meta(state_root, div_key)
    scoped_div = (
        staged_div.filter(pl.col("instrument_id").is_in(member_ids))
        if staged_div is not None and not staged_div.is_empty()
        else pl.DataFrame()
    )
    _write_dividend(
        state_root,
        div_key,
        scoped_div,
        watermark_date=end_d,
        save_meta=False,
    )

    if asset_class == "etf":
        _publish_staged_etf_nav(state_root, member_ids, open_days)

    if asset_class == "stock":
        staged_fin = read_fixture_meta(state_root, "staged_fin_statement_vintages")
        if staged_fin is not None and not staged_fin.is_empty():
            fin_cutoff = end_d + timedelta(days=90)
            scoped_fin = staged_fin.filter(
                pl.col("instrument_id").is_in(member_ids)
                & (pl.col("first_ann_date") <= fin_cutoff)
            )
            if not scoped_fin.is_empty():
                _write_financial_dataset(
                    state_root,
                    "fin_statement_vintages",
                    scoped_fin,
                    merge=True,
                )
        staged_basic = read_fixture_meta(state_root, "staged_eq_valuation_daily")
        if staged_basic is not None and not staged_basic.is_empty():
            scoped_basic = staged_basic.filter(
                pl.col("instrument_id").is_in(member_ids)
                & pl.col("trade_date").is_between(start_d, end_d)
            )
            if not scoped_basic.is_empty():
                _merge_and_write_yearly(
                    state_root,
                    "eq_valuation_daily",
                    scoped_basic,
                    key_cols=("instrument_id", "trade_date"),
                    merge=True,
                )

    ver = _merge_and_write_yearly(
        state_root,
        dataset_key,
        bars,
        key_cols=("instrument_id", "trade_date"),
        merge=True,
    )
    wm = _cat_store(state_root).get_watermark(dataset_key)
    if wm is not None and (
        wm.latest_business_date is None or wm.latest_business_date < end_d
    ):
        record_fixture_watermark(state_root, dataset_key, end_d, row_count=wm.row_count)
        ver = lake_version_id(state_root, dataset_key)
    return ver


def write_fixture_dataset(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    *,
    merge: bool = True,
    period: tuple[str, str] | None = None,
    watermark_date: date | None = None,
) -> str:
    """Write a fixture dataset frame into Lake v2 Tier 1 Parquet + Tier 2 SQLite."""
    _record_retained_period(state_root, dataset, period)
    if dataset == "calendar":
        upsert_fixture_calendar(state_root, frame)
        return lake_version_id(state_root, "eq_bar_daily")
    primary = _write_primary_bars(state_root, dataset, frame, merge=merge)
    if primary is not None:
        return primary
    if dataset in _EQUITY_OVERLAYS or dataset in _ETF_OVERLAYS:
        result = _write_overlay(state_root, dataset, frame)
    elif dataset in {
        "dividend",
        "etf_dividend",
        "ref_dividend",
        "etf_dividend_events",
        "corp_dividend_events",
    }:
        effective_wm = watermark_date or (
            _parse_date(period[1]) if period is not None else None
        )
        result = _write_dividend(
            state_root, dataset, frame, watermark_date=effective_wm
        )
    elif dataset in _FINANCIAL_STMTS or dataset in {
        "equity_financial_raw",
        "fin_statements_pit",
        "fin_statement_vintages",
    }:
        result = _write_financial_dataset(state_root, dataset, frame, merge=merge)
    elif dataset in _MARGIN_DATASETS:
        result = _write_margin(state_root, dataset, frame)
    elif dataset == "etf_reference":
        result = _apply_etf_reference(state_root, frame)
    elif dataset == "etf_share_conversions":
        result = _write_etf_share_conversions(state_root, frame)
    else:
        raise ValueError(f"Unknown fixture dataset: {dataset!r}")
    return result


def _etf_category_and_settlement(ticker: str) -> tuple[str, str]:
    if ticker == "511880.SH":
        return "money", "0"
    if ticker.startswith("511"):
        return "bond", "0"
    if ticker.startswith("518"):
        return "gold", "0"
    if ticker.startswith(("5109", "15994", "513")):
        return "cross_border", "0"
    if ticker == "159985.SZ":
        return "commodity_futures", "0"
    return "equity", "1"


def default_etf_reference_rows(tickers: tuple[str, ...]) -> pl.DataFrame:
    """Build standard dated ETF rule rows without relying on removed JSON whitelists."""
    rows: list[dict[str, str]] = []
    for ticker in tickers:
        category, settlement = _etf_category_and_settlement(ticker)
        for field, value, unit in (
            ("trading_category", category, "text"),
            ("trading_currency", "CNY", "text"),
            ("lot_size", "100", "count"),
            ("tick_size", "0.001", "price"),
            ("settlement_cycle", settlement, "days"),
        ):
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": field,
                    "value": value,
                    "unit": unit,
                    "effective_from": "2014-01-01",
                    "effective_to": "2026-12-31",
                    "basis": "lake-v2-fixture-rule",
                }
            )
        if ticker == "159915.SZ":
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": "price_limit_pct",
                    "value": "0.1",
                    "unit": "ratio",
                    "effective_from": "2014-01-01",
                    "effective_to": "2020-08-23",
                    "basis": "lake-v2-fixture-rule",
                }
            )
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": "price_limit_pct",
                    "value": "0.2",
                    "unit": "ratio",
                    "effective_from": "2020-08-24",
                    "effective_to": "2026-12-31",
                    "basis": "lake-v2-fixture-rule",
                }
            )
        else:
            limit_pct = "0.2" if ticker.startswith("588") else "0.1"
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": "price_limit_pct",
                    "value": limit_pct,
                    "unit": "ratio",
                    "effective_from": "2014-01-01",
                    "effective_to": "2026-12-31",
                    "basis": "lake-v2-fixture-rule",
                }
            )
    return pl.DataFrame(rows)


def default_etf_share_conversions() -> pl.DataFrame:
    """Return the fixture 159941.SZ 1:4 split declaration (2022-07-05)."""
    return pl.DataFrame(
        [
            {
                "source_ticker": "159941.SZ",
                "ex_date": date(2022, 7, 5),
                "effective_date": date(2022, 7, 5),
                "ann_date": date(2022, 6, 29),
                "announcement_date": date(2022, 6, 29),
                "record_date": date(2022, 7, 4),
                "pay_date": date(2022, 7, 5),
                "ratio": 4.0,
                "split_ratio": 4.0,
                "stk_div": 3.0,
            }
        ]
    )


def seed_weekday_calendar_range(state_root: Path, start: date, end: date) -> None:
    """Convenience helper to seed weekday open sessions in ``[start, end]``."""
    rows: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        rows.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    _ref_store(state_root).upsert_trading_calendar("SSE", rows)
