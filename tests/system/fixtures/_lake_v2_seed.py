"""Lake v2 seeding helpers shared by isolated Playwright system fixtures."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.state.control_store import (
    InstrumentMasterRow,
    LakeCommitRecord,
    StateControlStore,
)

_AssetLiteral = Literal["stock", "etf", "index", "futures"]

_EQUITY_OVERLAYS = frozenset({"adj_factor", "stock_status", "stock_limit"})
_ETF_OVERLAYS = frozenset({"fund_adj", "etf_nav", "etf_limit"})
_FINANCIAL_STMTS = {
    "income_statement": "income",
    "balance_sheet": "balancesheet",
    "cash_flow": "cashflow",
}
_MARGIN_DATASETS = frozenset({"margin_trading", "pledge_ratio", "smart_pledge_margin"})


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


def _store(state_root: Path) -> StateControlStore:
    return StateControlStore(state_root / "state")


def _writer(state_root: Path, store: StateControlStore) -> LakePartitionWriter:
    return LakePartitionWriter(lake_root=state_root / "lake", control_store=store)


def _reader(state_root: Path) -> LakePartitionReader:
    return LakePartitionReader(lake_root=state_root / "lake")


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
    """Register one fixture instrument in Tier 2 ``StateControlStore``."""
    asset = _asset_literal(reg.asset_class)
    row = InstrumentMasterRow(
        instrument_id=int(instrument_id),
        ts_code=reg.source_ticker,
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
        limit_pct=(
            limit_pct if limit_pct is not None else (0.10 if asset == "etf" else None)
        ),
        nav_lag_days=(
            nav_lag_days
            if nav_lag_days is not None
            else (0 if asset == "etf" else None)
        ),
    )
    _store(state_root).upsert_instruments([row])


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
        _store(state_root).upsert_trading_calendar("SSE", rows)


def lake_version_id(state_root: Path, dataset_key: str) -> str:
    """Return the current Lake v2 generation id for ``dataset_key``."""
    store = _store(state_root)
    wm = store.get_watermark(dataset_key)
    gen = max(
        store.latest_generation_id(dataset_key), wm.lake_generation_id if wm else 0
    )
    return f"lake-v2:{dataset_key}:gen-{max(gen, 1)}"


def record_fixture_watermark(
    state_root: Path,
    dataset_key: str,
    latest_business_date: date,
    *,
    row_count: int = 1,
) -> None:
    """Record a healthy Tier 2 watermark for ``dataset_key``."""
    store = _store(state_root)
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


def _ensure_date_col(frame: pl.DataFrame, col: str) -> pl.DataFrame:
    if col not in frame.columns:
        return frame
    dtype = frame.schema[col]
    if dtype == pl.Date:
        return frame
    if dtype == pl.String:
        return frame.with_columns(pl.col(col).str.slice(0, 10).str.to_date())
    return frame.with_columns(pl.col(col).cast(pl.Date))


def _attach_identity(frame: pl.DataFrame, store: StateControlStore) -> pl.DataFrame:
    if frame.is_empty():
        return frame
    if "source_ticker" in frame.columns and "ts_code" not in frame.columns:
        frame = frame.with_columns(pl.col("source_ticker").alias("ts_code"))
    instruments = store.list_instruments()
    code_to_id = {row.ts_code: row.instrument_id for row in instruments}
    id_to_code = {row.instrument_id: row.ts_code for row in instruments}
    if "instrument_id" not in frame.columns and "ts_code" in frame.columns:
        frame = frame.with_columns(
            pl.col("ts_code")
            .replace_strict(code_to_id, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        ).filter(pl.col("instrument_id").is_not_null())
    if "ts_code" not in frame.columns and "instrument_id" in frame.columns:
        frame = frame.with_columns(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .replace_strict(id_to_code, default="", return_dtype=pl.String)
            .alias("ts_code")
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


def _merge_and_write_yearly(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    date_col: str = "trade_date",
    merge: bool = True,
) -> str:
    store = _store(state_root)
    writer = _writer(state_root, store)
    reader = _reader(state_root)
    aligned = _align_to_schema(dataset_key, frame)
    if aligned.is_empty():
        return lake_version_id(state_root, dataset_key)
    years = sorted(
        {int(y) for y in aligned.get_column(date_col).dt.year().drop_nulls().to_list()}
    )
    for year in years:
        part = aligned.filter(pl.col(date_col).dt.year() == year)
        if merge:
            existing = reader.read_partition(dataset_key, partition_key=str(year))
            if existing is not None and not existing.is_empty():
                part = pl.concat([existing, part], how="vertical_relaxed").unique(
                    subset=list(key_cols), keep="last"
                )
        part = part.sort(list(key_cols))
        writer.write_partition(dataset_key, part, partition_key=str(year))
    return lake_version_id(state_root, dataset_key)


def _merge_and_write_all(
    state_root: Path,
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    merge: bool = True,
) -> str:
    store = _store(state_root)
    writer = _writer(state_root, store)
    reader = _reader(state_root)
    aligned = _align_to_schema(dataset_key, frame)
    all_partition = "all"
    if merge:
        existing = reader.read_partition(dataset_key, partition_key=all_partition)
        if existing is not None and not existing.is_empty():
            aligned = pl.concat([existing, aligned], how="vertical_relaxed").unique(
                subset=list(key_cols), keep="last"
            )
    if not aligned.is_empty():
        aligned = aligned.sort(list(key_cols))
    writer.write_partition(dataset_key, aligned, partition_key=all_partition)
    return lake_version_id(state_root, dataset_key)


def _overlay_yearly_columns(
    state_root: Path,
    dataset_key: str,
    overlay: pl.DataFrame,
    *,
    update_cols: tuple[str, ...],
) -> str:
    store = _store(state_root)
    writer = _writer(state_root, store)
    reader = _reader(state_root)
    overlay = _ensure_date_col(_attach_identity(overlay, store), "trade_date")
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
        )
    return lake_version_id(state_root, dataset_key)


_EQUITY_STATIC_DEFAULTS: tuple[tuple[str, pl.Expr], ...] = (
    ("board", pl.lit("main")),
    ("adj_factor", pl.lit(1.0)),
    ("limit_rule", pl.lit("main_10pct")),
    ("is_suspended", pl.lit(False)),
    ("is_st", pl.lit(False)),
    ("is_limit_up", pl.lit(False)),
    ("is_limit_down", pl.lit(False)),
    ("is_one_word_limit", pl.lit(False)),
    ("adj_status", pl.lit("ok")),
    ("source", pl.lit("tushare")),
)


def _normalize_equity_daily(
    frame: pl.DataFrame, store: StateControlStore
) -> pl.DataFrame:
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if df.is_empty():
        return df
    defaults = [
        expr.alias(col)
        for col, expr in _EQUITY_STATIC_DEFAULTS
        if col not in df.columns
    ]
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


def _normalize_etf_daily(frame: pl.DataFrame, store: StateControlStore) -> pl.DataFrame:
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if df.is_empty():
        return df
    defaults: list[pl.Expr] = []
    if "etf_category" not in df.columns:
        defaults.append(pl.lit("broad_index").alias("etf_category"))
    if "pre_close" not in df.columns and "close" in df.columns:
        defaults.append(pl.col("close").cast(pl.Float64).alias("pre_close"))
    if "fund_adj" not in df.columns:
        if "adj_factor" in df.columns:
            defaults.append(pl.col("adj_factor").cast(pl.Float64).alias("fund_adj"))
        else:
            defaults.append(pl.lit(1.0).alias("fund_adj"))
    if "adj_status" not in df.columns:
        defaults.append(pl.lit("ok").alias("adj_status"))
    if "settlement_cycle" not in df.columns:
        defaults.append(pl.lit(1).alias("settlement_cycle"))
    if "limit_pct" not in df.columns:
        defaults.append(pl.lit(0.10).alias("limit_pct"))
    if "source" not in df.columns:
        defaults.append(pl.lit("tushare").alias("source"))
    return df.with_columns(defaults) if defaults else df


def _normalize_index_daily(frame: pl.DataFrame) -> pl.DataFrame:
    df = _ensure_date_col(frame, "trade_date")
    if df.is_empty():
        return df
    if "index_code" not in df.columns:
        if "source_ticker" in df.columns:
            df = df.with_columns(pl.col("source_ticker").alias("index_code"))
        elif "ts_code" in df.columns:
            df = df.with_columns(pl.col("ts_code").alias("index_code"))
    if "market" not in df.columns:
        df = df.with_columns(pl.lit("CN").alias("market"))
    return df


def _normalize_financial_raw(
    frame: pl.DataFrame, store: StateControlStore, statement_type: str
) -> pl.DataFrame:
    df = _attach_identity(frame, store)
    if df.is_empty():
        return df
    if "end_date" not in df.columns and "report_date" in df.columns:
        df = df.with_columns(pl.col("report_date").alias("end_date"))
    if "ann_date" not in df.columns and "knowledge_date" in df.columns:
        df = df.with_columns(pl.col("knowledge_date").alias("ann_date"))
    if "f_ann_date" not in df.columns and "ann_date" in df.columns:
        df = df.with_columns(pl.col("ann_date").alias("f_ann_date"))
    for col in ("end_date", "ann_date", "f_ann_date"):
        df = _ensure_date_col(df, col)
    extras: list[pl.Expr] = []
    if "statement_type" not in df.columns:
        extras.append(pl.lit(statement_type).alias("statement_type"))
    if "report_type" not in df.columns:
        extras.append(pl.lit(1).alias("report_type"))
    if "update_flag" not in df.columns:
        extras.append(pl.lit(0).alias("update_flag"))
    if "total_revenue" not in df.columns and "revenue" in df.columns:
        extras.append(pl.col("revenue").cast(pl.Float64).alias("total_revenue"))
    if "n_income" not in df.columns and "net_profit" in df.columns:
        extras.append(pl.col("net_profit").cast(pl.Float64).alias("n_income"))
    if "total_hldr_eqy_exc_min_int" not in df.columns and "total_equity" in df.columns:
        extras.append(
            pl.col("total_equity").cast(pl.Float64).alias("total_hldr_eqy_exc_min_int")
        )
    return df.with_columns(extras) if extras else df


def _rebuild_ttm(state_root: Path) -> None:
    store = _store(state_root)
    reader = _reader(state_root)
    writer = _writer(state_root, store)
    raw = reader.read_dataset("equity_financial_raw")
    if raw is None or raw.is_empty():
        return
    ttm = build_financial_ttm(raw, control_store=store).frame
    if not ttm.is_empty():
        writer.write_partition("equity_financial_ttm", ttm, partition_key="all")


def _write_dividend(state_root: Path, dataset: str, frame: pl.DataFrame) -> str:
    store = _store(state_root)
    df = _attach_identity(frame, store)
    target = "etf_dividend" if dataset == "etf_dividend" else "ref_dividend"
    if df.is_empty():
        record_fixture_watermark(state_root, target, date(2026, 12, 31), row_count=0)
        return lake_version_id(state_root, target)
    renames = {
        "knowledge_date": "ann_date",
        "ex_dividend_date": "ex_date",
        "gross_dividend_per_share": (
            "div_cash" if target == "etf_dividend" else "cash_div_tax"
        ),
        "stock_dividend_ratio": "stk_div",
    }
    for old, new in renames.items():
        if old in df.columns and new not in df.columns:
            df = df.with_columns(pl.col(old).alias(new))
    for col in ("ann_date", "ex_date", "record_date", "pay_date"):
        df = _ensure_date_col(df, col)
    return _merge_and_write_all(
        state_root,
        target,
        df,
        key_cols=("instrument_id", "ann_date", "ex_date"),
    )


def _apply_etf_reference(state_root: Path, frame: pl.DataFrame) -> str:
    if frame.is_empty():
        return lake_version_id(state_root, "etf_daily")
    store = _store(state_root)
    by_code = {row.ts_code: row for row in store.list_instruments(asset_class="etf")}
    updated: list[InstrumentMasterRow] = []
    for code, grp in frame.group_by("source_ticker"):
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
        lim = float(kv["price_limit_pct"]) if "price_limit_pct" in kv else row.limit_pct
        cat = kv.get("trading_category", row.etf_category)
        updated.append(
            InstrumentMasterRow(
                instrument_id=row.instrument_id,
                ts_code=row.ts_code,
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
                limit_pct=lim,
                nav_lag_days=row.nav_lag_days,
            )
        )
    if updated:
        store.upsert_instruments(updated)
    return lake_version_id(state_root, "etf_daily")


def _write_margin(state_root: Path, dataset: str, frame: pl.DataFrame) -> str:
    store = _store(state_root)
    df = _ensure_date_col(_attach_identity(frame, store), "trade_date")
    if df.is_empty():
        return lake_version_id(state_root, "smart_pledge_margin")
    if "record_type" not in df.columns:
        rec_type = "pledge" if dataset == "pledge_ratio" else "margin"
        df = df.with_columns(pl.lit(rec_type).alias("record_type"))
    return _merge_and_write_yearly(
        state_root,
        "smart_pledge_margin",
        df,
        key_cols=("instrument_id", "trade_date", "record_type"),
    )


def _write_overlay(state_root: Path, dataset: str, frame: pl.DataFrame) -> str:
    if dataset == "adj_factor":
        return _overlay_yearly_columns(
            state_root, "equity_daily", frame, update_cols=("adj_factor",)
        )
    if dataset == "stock_status":
        return _overlay_yearly_columns(
            state_root, "equity_daily", frame, update_cols=("is_suspended", "is_st")
        )
    if dataset == "stock_limit":
        df = frame
        if "limit_up" in df.columns and "up_limit" not in df.columns:
            df = df.with_columns(pl.col("limit_up").alias("up_limit"))
        if "limit_down" in df.columns and "down_limit" not in df.columns:
            df = df.with_columns(pl.col("limit_down").alias("down_limit"))
        return _overlay_yearly_columns(
            state_root, "equity_daily", df, update_cols=("up_limit", "down_limit")
        )
    if dataset == "fund_adj":
        df = frame
        if "adj_factor" in df.columns and "fund_adj" not in df.columns:
            df = df.with_columns(pl.col("adj_factor").alias("fund_adj"))
        return _overlay_yearly_columns(
            state_root, "etf_daily", df, update_cols=("fund_adj",)
        )
    if dataset == "etf_nav":
        df = _ensure_date_col(frame, "trade_date")
        extras: list[pl.Expr] = []
        if "nav_as_of_date" not in df.columns and "trade_date" in df.columns:
            extras.append(pl.col("trade_date").alias("nav_as_of_date"))
        if "nav_available_date" not in df.columns and "trade_date" in df.columns:
            extras.append(
                (pl.col("trade_date") + pl.duration(days=1)).alias("nav_available_date")
            )
        if extras:
            df = df.with_columns(extras)
        return _overlay_yearly_columns(
            state_root,
            "etf_daily",
            df,
            update_cols=(
                "unit_nav",
                "accum_nav",
                "nav_as_of_date",
                "nav_available_date",
            ),
        )
    return lake_version_id(state_root, "etf_daily")


def _write_primary_bars(
    state_root: Path, dataset: str, frame: pl.DataFrame, *, merge: bool
) -> str | None:
    if dataset in {"stock_daily", "equity_daily"}:
        df = _normalize_equity_daily(frame, _store(state_root))
        return _merge_and_write_yearly(
            state_root,
            "equity_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
        )
    if dataset == "etf_daily":
        df = _normalize_etf_daily(frame, _store(state_root))
        return _merge_and_write_yearly(
            state_root,
            "etf_daily",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
        )
    if dataset == "index_daily":
        df = _normalize_index_daily(frame)
        return _merge_and_write_yearly(
            state_root,
            "index_daily",
            df,
            key_cols=("index_code", "trade_date"),
            merge=merge,
        )
    if dataset in {"stock_daily_basic", "equity_daily_basic", "valuation"}:
        df = _ensure_date_col(_attach_identity(frame, _store(state_root)), "trade_date")
        return _merge_and_write_yearly(
            state_root,
            "equity_daily_basic",
            df,
            key_cols=("instrument_id", "trade_date"),
            merge=merge,
        )
    return None


def _write_financial_dataset(
    state_root: Path, dataset: str, frame: pl.DataFrame, *, merge: bool
) -> str:
    stmt = _FINANCIAL_STMTS.get(dataset, "income")
    df = _normalize_financial_raw(frame, _store(state_root), stmt)
    ver = _merge_and_write_yearly(
        state_root,
        "equity_financial_raw",
        df,
        key_cols=("instrument_id", "end_date", "f_ann_date", "statement_type"),
        date_col="f_ann_date",
        merge=merge,
    )
    _rebuild_ttm(state_root)
    return ver


def write_fixture_dataset(
    state_root: Path,
    dataset: str,
    frame: pl.DataFrame,
    *,
    merge: bool = True,
) -> str:
    """Write a fixture dataset frame into Lake v2 Tier 1 Parquet + Tier 2 SQLite."""
    if dataset == "calendar":
        upsert_fixture_calendar(state_root, frame)
        return lake_version_id(state_root, "equity_daily")
    primary = _write_primary_bars(state_root, dataset, frame, merge=merge)
    if primary is not None:
        return primary
    if dataset in _EQUITY_OVERLAYS or dataset in _ETF_OVERLAYS:
        result = _write_overlay(state_root, dataset, frame)
    elif dataset in {"dividend", "etf_dividend", "ref_dividend"}:
        result = _write_dividend(state_root, dataset, frame)
    elif dataset in _FINANCIAL_STMTS or dataset == "equity_financial_raw":
        result = _write_financial_dataset(state_root, dataset, frame, merge=merge)
    elif dataset in _MARGIN_DATASETS:
        result = _write_margin(state_root, dataset, frame)
    elif dataset == "etf_reference":
        result = _apply_etf_reference(state_root, frame)
    else:
        result = lake_version_id(state_root, "etf_daily")
    return result


def default_etf_reference_rows(tickers: tuple[str, ...]) -> pl.DataFrame:
    """Build standard dated ETF rule rows without relying on removed JSON whitelists."""
    rows: list[dict[str, str]] = []
    for ticker in tickers:
        is_bond = ticker.startswith(("511",))
        is_gold = ticker.startswith(("518",))
        is_cross = ticker.startswith(("5109", "15994"))
        category = (
            "bond_money"
            if is_bond
            else "commodity"
            if is_gold
            else "cross_border"
            if is_cross
            else "equity"
        )
        settlement = "0" if (is_bond or is_gold or is_cross) else "1"
        limit_pct = "0.2" if ticker.startswith(("159915", "588")) else "0.1"
        for field, value, unit in (
            ("trading_category", category, "text"),
            ("trading_currency", "CNY", "text"),
            ("lot_size", "100", "count"),
            ("tick_size", "0.001", "price"),
            ("settlement_cycle", settlement, "days"),
            ("price_limit_pct", limit_pct, "ratio"),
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
    return pl.DataFrame(rows)


def default_etf_share_conversions() -> pl.DataFrame:
    """Return the fixture 159941.SZ 1:4 split declaration (2022-07-05)."""
    return pl.DataFrame(
        [
            {
                "source_ticker": "159941.SZ",
                "ex_date": date(2022, 7, 5),
                "ann_date": date(2022, 7, 1),
                "record_date": date(2022, 7, 4),
                "pay_date": date(2022, 7, 5),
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
    _store(state_root).upsert_trading_calendar("SSE", rows)
