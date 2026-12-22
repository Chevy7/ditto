"""Stage 4: Zero-network Polars 27->34 table orthogonal Parquet staging transforms."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import polars as pl
from ditto_data.ingestion.fetchers.cn_macro import (
    CN_BOND_CODE_TO_RATE_VENDOR_CODE,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.lake.contracts import build_parquet_lineage_metadata
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.intervals import (
    SW_2021_CUTOVER_DATE,
    build_margin_eligibility_intervals,
    build_security_status_intervals,
    build_sw_pit_industry_intervals,
)
from ditto_data.lake.layout import (
    LAKE_PARQUET_COMPRESSION,
    LAKE_PARQUET_COMPRESSION_LEVEL,
    LAKE_PARQUET_DATA_PAGE_SIZE,
    LAKE_PARQUET_ROW_GROUP_SIZE,
    LAKE_PARQUET_STATISTICS,
    get_lake_dataset_spec,
)
from ditto_data.lake.schemas import empty_lake_frame, validate_and_align_frame
from ditto_data.reference.store import ReferenceStore

from ditto_application.processes.maintenance._g5_contracts import (
    DataArchitectureMigrationError,
    Legacy27DatasetDef,
    StagedPartition,
)

__all__ = [
    "stage_all_34_parquet_transforms",
]

_HASH_CHUNK_BYTES: Final[int] = 1024 * 1024
_WEEKEND_WEEKDAY: Final[int] = 5

_EVENT_TARGET_KEYS: Final[frozenset[str]] = frozenset(
    {
        "etf_dividend_events",
        "fin_earnings_events",
        "corp_dividend_events",
        "corp_repurchase_events",
        "corp_share_unlock_events",
        "corp_insider_trade_events",
        "corp_holder_count_events",
    }
)

_MARGIN_BALANCE_COLUMNS: Final[tuple[str, ...]] = (
    "margin_buy_balance",
    "margin_buy_amount",
    "margin_repay_amount",
    "short_sell_balance",
    "short_sell_volume",
    "short_sell_balance_shares",
    "total_margin_short_balance",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _next_open_day(day: date, ref_store: ReferenceStore) -> date:
    try:
        return ref_store.first_trading_day_strictly_after(day, exchange="SSE")
    except LookupError:
        cur = day + timedelta(days=1)
        while cur.weekday() >= _WEEKEND_WEEKDAY:
            cur += timedelta(days=1)
        return cur


def _offset_open_days(day: date, offset: int, ref_store: ReferenceStore) -> date:
    try:
        return ref_store.offset_trading_days(day, offset, exchange="SSE")
    except LookupError:
        cur = day
        remaining = abs(offset)
        step = 1 if offset >= 0 else -1
        while remaining > 0:
            cur += timedelta(days=step)
            if cur.weekday() < _WEEKEND_WEEKDAY:
                remaining -= 1
        return cur


def _map_date_column(
    frame: pl.DataFrame,
    source_col: str,
    target_col: str,
    mapper: dict[date, date],
) -> pl.DataFrame:
    if not mapper:
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    lookup = pl.DataFrame(
        {
            "_src_d": list(mapper.keys()),
            "_mapped_d": list(mapper.values()),
        },
        schema={"_src_d": pl.Date, "_mapped_d": pl.Date},
    )
    return (
        frame.with_columns(pl.col(source_col).cast(pl.Date).alias("_src_d"))
        .join(lookup, on="_src_d", how="left")
        .with_columns(pl.col("_mapped_d").cast(pl.Date).alias(target_col))
        .drop(["_src_d", "_mapped_d"])
    )


def _attach_next_open_date(
    frame: pl.DataFrame,
    source_col: str,
    ref_store: ReferenceStore,
    *,
    target_col: str = "available_date",
    preserve_existing: bool = False,
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    unique_days = [
        d
        for d in frame.get_column(source_col)
        .cast(pl.Date)
        .drop_nulls()
        .unique()
        .to_list()
        if isinstance(d, date)
    ]
    day_map = {d: _next_open_day(d, ref_store) for d in unique_days}
    if preserve_existing and target_col in frame.columns:
        mapped = _map_date_column(frame, source_col, "_derived_avail", day_map)
        return mapped.with_columns(
            pl.coalesce(pl.col(target_col).cast(pl.Date), pl.col("_derived_avail"))
            .cast(pl.Date)
            .alias(target_col)
        ).drop("_derived_avail")
    return _map_date_column(frame, source_col, target_col, day_map)


def _attach_offset_open_date(
    frame: pl.DataFrame,
    source_col: str,
    offset: int,
    ref_store: ReferenceStore,
    *,
    target_col: str = "available_date",
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    unique_days = [
        d
        for d in frame.get_column(source_col)
        .cast(pl.Date)
        .drop_nulls()
        .unique()
        .to_list()
        if isinstance(d, date)
    ]
    day_map = {d: _offset_open_days(d, offset, ref_store) for d in unique_days}
    return _map_date_column(frame, source_col, target_col, day_map)


def _build_vendor_code_map(ref_store: ReferenceStore) -> dict[str, int]:
    return {
        row.ts_code.strip().upper(): row.instrument_id
        for row in ref_store.list_instruments()
    }


def _map_code_to_id(
    frame: pl.DataFrame,
    code_col: str,
    code_map: dict[str, int],
    *,
    target_col: str = "instrument_id",
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Int64).alias(target_col))
    out = frame.with_columns(
        pl.col(code_col)
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .replace_strict(code_map, default=None, return_dtype=pl.Int64)
        .alias(target_col)
    )
    missing_cnt = out.filter(pl.col(target_col).is_null()).height
    if missing_cnt > 0:
        samples = (
            out.filter(pl.col(target_col).is_null())
            .select(code_col)
            .unique()
            .head(5)
            .get_column(code_col)
            .to_list()
        )
        msg = (
            f"Unresolved {code_col} values while mapping to {target_col}: "
            f"{missing_cnt} row(s), sample={samples}"
        )
        raise DataArchitectureMigrationError(msg)
    return out


def _extract_max_business_date(dataset_key: str, frame: pl.DataFrame) -> date | None:
    if frame.is_empty():
        return None
    date_col = get_lake_dataset_spec(dataset_key).date_column
    if date_col not in frame.columns:
        return None
    non_null = frame.get_column(date_col).drop_nulls()
    if non_null.len() == 0:
        return None
    val = non_null.max()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return None


def _write_staged_parquet(
    dataset_key: str,
    source_dataset_key: str,
    partition_key: str,
    frame: pl.DataFrame,
    *,
    staging_root: Path,
    lake_root: Path,
) -> StagedPartition:
    aligned = validate_and_align_frame(dataset_key, frame)
    spec = get_lake_dataset_spec(dataset_key)
    target_path = spec.partition_path(lake_root, partition_key)
    rel_path = target_path.relative_to(lake_root)
    staged_path = staging_root / rel_path
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    metadata = build_parquet_lineage_metadata(dataset_key)
    aligned.write_parquet(
        staged_path,
        compression=LAKE_PARQUET_COMPRESSION,
        compression_level=LAKE_PARQUET_COMPRESSION_LEVEL,
        row_group_size=LAKE_PARQUET_ROW_GROUP_SIZE,
        data_page_size=LAKE_PARQUET_DATA_PAGE_SIZE,
        statistics=LAKE_PARQUET_STATISTICS,
        metadata=metadata,
    )
    checksum = _sha256_file(staged_path)
    return StagedPartition(
        dataset_key=dataset_key,
        source_dataset_key=source_dataset_key,
        partition_key=partition_key,
        staged_path=staged_path,
        relative_path=str(rel_path),
        row_count=aligned.height,
        checksum_sha256=checksum,
        max_business_date=_extract_max_business_date(dataset_key, aligned),
    )


def _compact_security_status_transitions(
    status_parts: list[pl.DataFrame],
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    """Vectorized run-length compaction of ``eq_bars_daily.is_st`` into SCD2."""
    if not status_parts:
        return empty_lake_frame("ref_security_status_intervals")
    combined = (
        pl.concat(status_parts, how="vertical")
        .with_columns(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("is_st").cast(pl.Boolean).fill_null(False),
        )
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if combined.is_empty():
        return empty_lake_frame("ref_security_status_intervals")

    # Retain only initial row and state-change rows per instrument before sealing.
    transitions = (
        combined.with_columns(
            pl.col("is_st").shift(1).over("instrument_id").alias("_prev_st")
        )
        .filter(pl.col("_prev_st").is_null() | (pl.col("is_st") != pl.col("_prev_st")))
        .drop("_prev_st")
    )

    name_map = {row.instrument_id: row.name for row in ref_store.list_instruments()}
    name_df = pl.DataFrame(
        {
            "instrument_id": list(name_map.keys()),
            "historical_name": list(name_map.values()),
        },
        schema={"instrument_id": pl.Int64, "historical_name": pl.String},
    )
    enriched = transitions.join(name_df, on="instrument_id", how="left").with_columns(
        pl.when(pl.col("is_st"))
        .then(pl.lit("eq_bars_daily_is_st", dtype=pl.String))
        .otherwise(pl.lit(None, dtype=pl.String))
        .alias("status_reason")
    )
    return build_security_status_intervals(enriched)


def _compact_margin_eligibility_transitions(
    margin_elig_parts: list[pl.DataFrame],
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    """Vectorized run-length compaction of margin eligibility across all years."""
    if not margin_elig_parts:
        return empty_lake_frame("ref_margin_eligibility_intervals")
    active = (
        pl.concat(margin_elig_parts, how="vertical")
        .select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
        )
        .drop_nulls()
        .unique()
    )
    if active.is_empty():
        return empty_lake_frame("ref_margin_eligibility_intervals")

    all_dates = (
        active.select("trade_date")
        .unique()
        .sort("trade_date")
        .with_row_index("_day_idx")
    )
    max_day_idx = all_dates.height - 1

    indexed = (
        active.join(all_dates, on="trade_date", how="inner")
        .sort(["instrument_id", "_day_idx"])
        .with_columns(
            pl.col("_day_idx").shift(1).over("instrument_id").alias("_prev_idx"),
            pl.col("_day_idx").shift(-1).over("instrument_id").alias("_next_idx"),
        )
    )

    # Entry transitions: first active day or re-entry after a gap.
    entries = indexed.filter(
        pl.col("_prev_idx").is_null() | (pl.col("_day_idx") > pl.col("_prev_idx") + 1)
    ).select(
        pl.col("instrument_id"),
        pl.col("trade_date"),
        pl.lit(True, dtype=pl.Boolean).alias("is_margin_buy_eligible"),
        pl.lit(True, dtype=pl.Boolean).alias("is_short_sell_eligible"),
    )

    # Exit transitions: gap starts at (_day_idx + 1) when next active day > _day_idx + 1
    # or when the instrument is no longer active on max_day_idx.
    exit_indices = (
        indexed.filter(
            (
                pl.col("_next_idx").is_not_null()
                & (pl.col("_next_idx") > pl.col("_day_idx") + 1)
            )
            | (pl.col("_next_idx").is_null() & (pl.col("_day_idx") < max_day_idx))
        )
        .select(
            pl.col("instrument_id"),
            (pl.col("_day_idx") + 1).cast(pl.UInt32).alias("_day_idx"),
        )
        .join(all_dates, on="_day_idx", how="inner")
        .select(
            pl.col("instrument_id"),
            pl.col("trade_date"),
            pl.lit(False, dtype=pl.Boolean).alias("is_margin_buy_eligible"),
            pl.lit(False, dtype=pl.Boolean).alias("is_short_sell_eligible"),
        )
    )

    transitions = pl.concat([entries, exit_indices], how="vertical").sort(
        ["instrument_id", "trade_date"]
    )
    return build_margin_eligibility_intervals(transitions, reference_store=ref_store)


def _split_etf_bars_nav(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    bar_df = raw
    has_nav_cols = any(
        c in raw.columns for c in ("unit_nav", "accum_nav", "fund_shares")
    )
    if not has_nav_cols:
        return bar_df, empty_lake_frame("etf_nav_daily")

    nav_filter = pl.lit(False)
    for col in ("unit_nav", "accum_nav", "fund_shares"):
        if col in raw.columns:
            nav_filter = nav_filter | pl.col(col).is_not_null()
    nav_raw = raw.filter(nav_filter)
    if nav_raw.is_empty():
        return bar_df, empty_lake_frame("etf_nav_daily")

    if (
        "nav_available_date" in nav_raw.columns
        and "available_date" not in nav_raw.columns
    ):
        nav_raw = nav_raw.rename({"nav_available_date": "available_date"})
    nav_with_avail = _attach_next_open_date(
        nav_raw,
        "trade_date",
        ref_store,
        target_col="available_date",
        preserve_existing=True,
    )
    if "share_available_date" not in nav_with_avail.columns:
        nav_with_avail = _attach_next_open_date(
            nav_with_avail,
            "trade_date",
            ref_store,
            target_col="_share_next_open",
        )
        if "fund_shares" in nav_with_avail.columns:
            nav_with_avail = nav_with_avail.with_columns(
                pl.when(pl.col("fund_shares").is_not_null())
                .then(pl.col("_share_next_open"))
                .otherwise(None)
                .cast(pl.Date)
                .alias("share_available_date")
            ).drop("_share_next_open")
        else:
            nav_with_avail = nav_with_avail.with_columns(
                pl.lit(None, dtype=pl.Date).alias("share_available_date")
            ).drop("_share_next_open")
    return bar_df, nav_with_avail


def _split_idx_bars(
    raw: pl.DataFrame,
    code_map: dict[str, int],
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    is_global = (
        pl.col("market").cast(pl.String).str.strip_chars().str.to_uppercase()
        == "GLOBAL"
        if "market" in raw.columns
        else pl.lit(False)
    )
    cn_raw = raw.filter(~is_global)
    gl_raw = raw.filter(is_global)

    cn_df = empty_lake_frame("idx_bar_daily")
    if not cn_raw.is_empty():
        if "instrument_id" not in cn_raw.columns and "index_code" in cn_raw.columns:
            cn_raw = _map_code_to_id(cn_raw, "index_code", code_map)
        cn_df = cn_raw.unique(subset=["instrument_id", "trade_date"], keep="last")

    gl_df = empty_lake_frame("idx_global_bar_daily")
    if not gl_raw.is_empty():
        if "instrument_id" not in gl_raw.columns and "index_code" in gl_raw.columns:
            gl_raw = _map_code_to_id(gl_raw, "index_code", code_map)
        gl_df = _attach_next_open_date(
            gl_raw.unique(subset=["instrument_id", "trade_date"], keep="last"),
            "trade_date",
            ref_store,
        )
    return cn_df, gl_df


def _split_macro_cn(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    bond_codes = list(CN_BOND_CODE_TO_RATE_VENDOR_CODE)
    is_bond = pl.col("indicator_code").cast(pl.String).is_in(bond_codes)
    if "source" in raw.columns:
        is_bond = is_bond | (
            pl.col("source").cast(pl.String).str.strip_chars().str.to_lowercase()
            == "cn_bond"
        )
    bond_raw = raw.filter(is_bond)
    macro_raw = raw.filter(~is_bond)

    rate_df = (
        shape_cn_bond_yield_to_rate_daily(bond_raw, reference_store=ref_store)
        if not bond_raw.is_empty()
        else empty_lake_frame("rate_cn_yield_daily")
    )

    macro_df = empty_lake_frame("macro_cn_indicator_vintages")
    if not macro_raw.is_empty():
        working = macro_raw
        if "period_end" in working.columns and "period_end_date" not in working.columns:
            working = working.rename({"period_end": "period_end_date"})
        if "ann_date" not in working.columns:
            ann_src = (
                "available_date" if "available_date" in working.columns else "obs_date"
            )
            working = working.with_columns(
                pl.col(ann_src).cast(pl.Date).alias("ann_date")
            )
        working = _attach_next_open_date(
            working,
            "ann_date",
            ref_store,
            target_col="available_date",
            preserve_existing=False,
        )
        macro_df = working.sort(
            ["indicator_code", "obs_date", "available_date", "ann_date"]
        ).unique(subset=["indicator_code", "obs_date", "available_date"], keep="last")
    return macro_df, rate_df


def _split_fx_commodity(
    raw: pl.DataFrame,
    code_map: dict[str, int],
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    cat_expr = (
        pl.col("category").cast(pl.String).str.strip_chars().str.to_lowercase()
        if "category" in raw.columns
        else pl.lit("fx")
    )
    fx_raw = raw.filter(cat_expr != "commodity")
    cmd_raw = raw.filter(cat_expr == "commodity")

    fx_df = empty_lake_frame("fx_bar_daily")
    if not fx_raw.is_empty():
        if "instrument_id" not in fx_raw.columns and "symbol" in fx_raw.columns:
            fx_raw = _map_code_to_id(fx_raw, "symbol", code_map)
        fx_df = _attach_next_open_date(
            fx_raw.unique(subset=["instrument_id", "trade_date"], keep="last"),
            "trade_date",
            ref_store,
        )

    cmd_df = empty_lake_frame("commodity_spot_bar_daily")
    if not cmd_raw.is_empty():
        if "instrument_id" not in cmd_raw.columns and "symbol" in cmd_raw.columns:
            cmd_raw = _map_code_to_id(cmd_raw, "symbol", code_map)
        cmd_df = _attach_next_open_date(
            cmd_raw.unique(subset=["instrument_id", "trade_date"], keep="last"),
            "trade_date",
            ref_store,
        )
    return fx_df, cmd_df


def _transform_ref_industry(raw: pl.DataFrame) -> pl.DataFrame:
    if raw.is_empty():
        return empty_lake_frame("ref_industry_intervals")
    if "taxonomy" in raw.columns:
        tax_values = set(raw.get_column("taxonomy").drop_nulls().unique().to_list())
        sw2014 = raw.filter(pl.col("taxonomy") == "sw_2014")
        sw2021 = raw.filter(pl.col("taxonomy") == "sw_2021")
        if "sw_2014" in tax_values or "sw_2021" in tax_values:
            return build_sw_pit_industry_intervals(sw2014, sw2021)

    working = raw.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    )
    if "available_date" not in working.columns:
        working = working.with_columns(pl.col("effective_from").alias("available_date"))
    # Materialize sw_2014 (pre-cutover history), sw_2021 (clamped >= 2021-12-13),
    # and continuous non-look-ahead sw_pit via the authoritative builder.
    sw2014_part = working.filter(pl.col("effective_from") < SW_2021_CUTOVER_DATE)
    return build_sw_pit_industry_intervals(
        sw_2014_frame=sw2014_part,
        sw_2021_frame=working,
    )


def _transform_fin_statements_all(
    files: list[Path],
    ref_store: ReferenceStore,
    *,
    staging_root: Path,
    lake_root: Path,
) -> tuple[list[StagedPartition], pl.DataFrame, int]:
    """Load ``fin_statements_pit``, attach strict ``available_date`` & repartition."""
    if not files:
        return [], empty_lake_frame("fin_statement_vintages"), 0
    parts = [pl.read_parquet(p) for p in files]
    total_source_rows = sum(df.height for df in parts)
    raw = pl.concat(parts, how="diagonal_relaxed")
    if raw.is_empty():
        return [], empty_lake_frame("fin_statement_vintages"), total_source_rows

    working = raw.with_columns(
        pl.col("first_ann_date").cast(pl.Date),
        pl.col("ann_date").cast(pl.Date),
        pl.col("report_type").cast(pl.Int64).fill_null(1),
        pl.col("update_flag").cast(pl.Int64).fill_null(0),
    )
    eff_ann = (
        pl.when(
            (pl.col("update_flag") == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce(pl.col("first_ann_date"), pl.col("ann_date")))
    )
    working = working.with_columns(eff_ann.alias("_eff_ann_date")).filter(
        pl.col("_eff_ann_date").is_not_null()
    )
    with_avail = _attach_next_open_date(
        working,
        "_eff_ann_date",
        ref_store,
        target_col="available_date",
        preserve_existing=False,
    )

    pk_cols = [
        "instrument_id",
        "period_end_date",
        "available_date",
        "statement_type",
        "report_type",
    ]
    non_pk_cols = [
        c
        for c in with_avail.columns
        if c not in pk_cols and c not in {"_eff_ann_date", "ticker"}
    ]
    # Coalesce non-null fields within same-Monday PK groups (update_flag=1 first).
    deduped = (
        with_avail.sort(
            [*pk_cols, "update_flag", "_eff_ann_date"],
            descending=[False, False, False, False, False, True, True],
            nulls_last=True,
        )
        .group_by(pk_cols, maintain_order=False)
        .agg([pl.col(c).drop_nulls().first().alias(c) for c in non_pk_cols])
    )
    aligned = validate_and_align_frame("fin_statement_vintages", deduped)
    with_yr = aligned.with_columns(
        pl.col("available_date").dt.year().alias("_avail_yr")
    )
    years = sorted(
        int(y) for y in with_yr.get_column("_avail_yr").drop_nulls().unique().to_list()
    )
    staged: list[StagedPartition] = []
    for yr in years:
        sub = with_yr.filter(pl.col("_avail_yr") == yr).drop("_avail_yr")
        staged.append(
            _write_staged_parquet(
                "fin_statement_vintages",
                "fin_statements_pit",
                str(yr),
                sub,
                staging_root=staging_root,
                lake_root=lake_root,
            )
        )
    return staged, aligned, total_source_rows


def _transform_fin_metrics_ttm(
    legacy_metrics_path: Path | None,
    all_statements: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, int]:
    """Upgrade ``fin_metrics_ttm`` with strict ``available_date`` or rebuild offline."""
    if legacy_metrics_path is None or not legacy_metrics_path.is_file():
        if all_statements.is_empty():
            return empty_lake_frame("fin_metric_vintages"), 0
        rebuilt = build_financial_ttm(all_statements, reference_store=ref_store)
        return rebuilt.frame, 0

    raw = pl.read_parquet(legacy_metrics_path)
    source_rows = raw.height
    if raw.is_empty():
        if not all_statements.is_empty():
            rebuilt = build_financial_ttm(all_statements, reference_store=ref_store)
            return rebuilt.frame, 0
        return empty_lake_frame("fin_metric_vintages"), 0

    # Derive effective disclosure date while respecting restatement rows
    # (where original available_date >= ann_date > first_ann_date).
    has_old_avail = "available_date" in raw.columns
    working = raw.with_columns(
        pl.col("first_ann_date").cast(pl.Date),
        pl.col("ann_date").cast(pl.Date),
        (
            pl.col("available_date").cast(pl.Date).alias("_old_avail")
            if has_old_avail
            else pl.lit(None, dtype=pl.Date).alias("_old_avail")
        ),
    )
    eff_ann = (
        pl.when(
            pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
            & pl.col("_old_avail").is_not_null()
            & (pl.col("_old_avail") >= pl.col("ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce(pl.col("first_ann_date"), pl.col("ann_date")))
    )
    working = working.with_columns(eff_ann.alias("_eff_ann_date"))
    with_strict_avail = _attach_next_open_date(
        working,
        "_eff_ann_date",
        ref_store,
        target_col="_computed_avail",
        preserve_existing=False,
    ).with_columns(
        pl.coalesce(pl.col("_computed_avail"), pl.col("_old_avail"))
        .cast(pl.Date)
        .alias("available_date")
    )

    pk_cols = ["instrument_id", "period_end_date", "available_date"]
    drop_cols = {
        "_old_avail",
        "_eff_ann_date",
        "_computed_avail",
        "ticker",
        "total_assets",
        "total_liabilities",
        "parent_equity",
    }
    value_cols = [
        c for c in with_strict_avail.columns if c not in pk_cols and c not in drop_cols
    ]
    deduped = (
        with_strict_avail.sort(
            [*pk_cols, "_eff_ann_date", "ann_date"],
            descending=[False, False, False, True, True],
            nulls_last=True,
        )
        .group_by(pk_cols, maintain_order=False)
        .agg([pl.col(c).drop_nulls().first().alias(c) for c in value_cols])
    )
    return validate_and_align_frame("fin_metric_vintages", deduped), source_rows


def _transform_index_or_futures_target(
    target_key: str,
    frame: pl.DataFrame,
    *,
    code_map: dict[str, int],
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    if target_key == "idx_valuation_daily":
        if "instrument_id" not in frame.columns and "index_code" in frame.columns:
            frame = _map_code_to_id(frame, "index_code", code_map)
        return _attach_next_open_date(frame, "trade_date", ref_store)
    if target_key == "idx_constituent_weight_monthly":
        if "index_instrument_id" not in frame.columns and "index_code" in frame.columns:
            frame = _map_code_to_id(
                frame, "index_code", code_map, target_col="index_instrument_id"
            )
        return _attach_next_open_date(frame, "obs_date", ref_store)
    if target_key == "idx_sector_moneyflow_daily":
        if "taxonomy" not in frame.columns:
            return frame.with_columns(pl.lit("ths", dtype=pl.String).alias("taxonomy"))
        return frame
    if (
        target_key == "fut_index_basis_daily"
        and "instrument_id" not in frame.columns
        and "product" in frame.columns
    ):
        return _map_code_to_id(frame, "product", code_map)
    return frame


def _transform_single_target(
    target_key: str,
    raw: pl.DataFrame,
    *,
    code_map: dict[str, int],
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    if target_key in {
        "idx_valuation_daily",
        "idx_constituent_weight_monthly",
        "idx_sector_moneyflow_daily",
        "fut_index_basis_daily",
    }:
        return _transform_index_or_futures_target(
            target_key, raw, code_map=code_map, ref_store=ref_store
        )
    if target_key == "corp_equity_pledge_weekly":
        return _attach_offset_open_date(raw, "trade_date", 2, ref_store)
    if target_key == "ref_industry_intervals":
        return _transform_ref_industry(raw)
    if target_key in _EVENT_TARGET_KEYS:
        return enrich_event_lifecycle_columns(
            target_key, raw, reference_store=ref_store
        )
    return raw


def _split_margin_rows(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Split ``eq_margin_daily`` into balance rows and active eligibility keys."""
    if raw.is_empty():
        return empty_lake_frame("eq_margin_daily"), pl.DataFrame()

    has_balance = pl.lit(False)
    for col in _MARGIN_BALANCE_COLUMNS:
        if col in raw.columns:
            has_balance = has_balance | pl.col(col).is_not_null()

    is_elig = has_balance
    if "is_margin_eligible" in raw.columns:
        is_elig = is_elig | pl.col("is_margin_eligible").cast(pl.Boolean).fill_null(
            False
        )
    elig_keys = raw.filter(is_elig).select("instrument_id", "trade_date")

    balance_rows = raw.filter(has_balance)
    margin_df = (
        _attach_next_open_date(balance_rows, "trade_date", ref_store)
        if not balance_rows.is_empty()
        else empty_lake_frame("eq_margin_daily")
    )
    return margin_df, elig_keys


def _stage_pair_split(
    pairs: tuple[tuple[str, pl.DataFrame], ...],
    *,
    source_key: str,
    part_key: str,
    staging_root: Path,
    lake_root: Path,
) -> list[StagedPartition]:
    out: list[StagedPartition] = []
    for target_key, sub_df in pairs:
        if not sub_df.is_empty():
            out.append(
                _write_staged_parquet(
                    target_key,
                    source_key,
                    part_key,
                    sub_df,
                    staging_root=staging_root,
                    lake_root=lake_root,
                )
            )
    return out


@dataclass(slots=True)
class _StageContext:
    code_map: dict[str, int]
    ref_store: ReferenceStore
    staging_root: Path
    lake_root: Path
    status_parts: list[pl.DataFrame] = field(default_factory=list)
    margin_elig_parts: list[pl.DataFrame] = field(default_factory=list)


def _split_multi_target_partition(
    old_key: str,
    part_key: str,
    raw: pl.DataFrame,
    ctx: _StageContext,
) -> tuple[str, tuple[tuple[str, pl.DataFrame], ...]] | None:
    if old_key == "etf_bars_nav_daily":
        bar_df, nav_df = _split_etf_bars_nav(raw, ctx.ref_store)
        return part_key, (("etf_bar_daily", bar_df), ("etf_nav_daily", nav_df))
    if old_key == "idx_bars_daily":
        cn_df, gl_df = _split_idx_bars(raw, ctx.code_map, ctx.ref_store)
        return part_key, (("idx_bar_daily", cn_df), ("idx_global_bar_daily", gl_df))
    if old_key == "macro_cn_indicators_pit":
        macro_df, rate_df = _split_macro_cn(raw, ctx.ref_store)
        return "all", (
            ("macro_cn_indicator_vintages", macro_df),
            ("rate_cn_yield_daily", rate_df),
        )
    if old_key == "macro_us_indicators_pit":
        macro_df, rate_df = split_us_macro_and_rate_yields(
            raw, reference_store=ctx.ref_store
        )
        return "all", (
            ("macro_us_indicator_vintages", macro_df),
            ("rate_us_yield_daily", rate_df),
        )
    if old_key == "mkt_fx_commodity_bars_daily":
        fx_df, cmd_df = _split_fx_commodity(raw, ctx.code_map, ctx.ref_store)
        return part_key, (("fx_bar_daily", fx_df), ("commodity_spot_bar_daily", cmd_df))
    return None


def _stage_one_partition(
    entry: Legacy27DatasetDef,
    part_key: str,
    raw: pl.DataFrame,
    ctx: _StageContext,
) -> list[StagedPartition]:
    if entry.old_key == "eq_bars_daily":
        if raw.is_empty():
            return []
        if {"instrument_id", "trade_date", "is_st"}.issubset(raw.columns):
            ctx.status_parts.append(raw.select("instrument_id", "trade_date", "is_st"))
        return [
            _write_staged_parquet(
                "eq_bar_daily",
                entry.old_key,
                part_key,
                raw,
                staging_root=ctx.staging_root,
                lake_root=ctx.lake_root,
            )
        ]
    if entry.old_key == "eq_margin_daily":
        margin_df, elig_keys = _split_margin_rows(raw, ctx.ref_store)
        if not elig_keys.is_empty():
            ctx.margin_elig_parts.append(elig_keys)
        return _stage_pair_split(
            (("eq_margin_daily", margin_df),),
            source_key=entry.old_key,
            part_key=part_key,
            staging_root=ctx.staging_root,
            lake_root=ctx.lake_root,
        )
    multi = _split_multi_target_partition(entry.old_key, part_key, raw, ctx)
    if multi is not None:
        eff_part_key, pairs = multi
        return _stage_pair_split(
            pairs,
            source_key=entry.old_key,
            part_key=eff_part_key,
            staging_root=ctx.staging_root,
            lake_root=ctx.lake_root,
        )
    target_key = entry.target_keys[0]
    transformed = _transform_single_target(
        target_key, raw, code_map=ctx.code_map, ref_store=ctx.ref_store
    )
    return _stage_pair_split(
        ((target_key, transformed),),
        source_key=entry.old_key,
        part_key=part_key,
        staging_root=ctx.staging_root,
        lake_root=ctx.lake_root,
    )


def stage_all_34_parquet_transforms(
    discovered: list[tuple[Legacy27DatasetDef, str, Path]],
    *,
    ref_store: ReferenceStore,
    staging_root: Path,
    lake_root: Path,
) -> tuple[list[StagedPartition], int, int]:
    """
    Transform all discovered 27-table Parquet partitions into 34 canonical tables.

    Zero network calls. Writes into ``staging_root`` using ``statistics="full"``,
    ``data_page_size=65_536``, Zstd-3 compression, and ``LakeFieldContract``
    footer lineage metadata.
    """
    staged: list[StagedPartition] = []
    total_source_rows = 0
    ctx = _StageContext(
        code_map=_build_vendor_code_map(ref_store),
        ref_store=ref_store,
        staging_root=staging_root,
        lake_root=lake_root,
    )

    fin_statement_files: list[Path] = []
    fin_metrics_path: Path | None = None

    for entry, part_key, src_path in discovered:
        if entry.old_key == "fin_statements_pit":
            fin_statement_files.append(src_path)
            continue
        if entry.old_key == "fin_metrics_ttm":
            fin_metrics_path = src_path
            continue
        raw = pl.read_parquet(src_path)
        total_source_rows += raw.height
        staged.extend(_stage_one_partition(entry, part_key, raw, ctx))

    stmt_staged, all_statements, stmt_src_rows = _transform_fin_statements_all(
        fin_statement_files,
        ref_store,
        staging_root=staging_root,
        lake_root=lake_root,
    )
    total_source_rows += stmt_src_rows
    staged.extend(stmt_staged)

    metrics_df, metrics_src_rows = _transform_fin_metrics_ttm(
        fin_metrics_path, all_statements, ref_store
    )
    total_source_rows += metrics_src_rows
    staged.extend(
        _stage_pair_split(
            (("fin_metric_vintages", metrics_df),),
            source_key="fin_metrics_ttm",
            part_key="all",
            staging_root=staging_root,
            lake_root=lake_root,
        )
    )

    if ctx.status_parts:
        status_df = _compact_security_status_transitions(ctx.status_parts, ref_store)
        staged.extend(
            _stage_pair_split(
                (("ref_security_status_intervals", status_df),),
                source_key="eq_bars_daily",
                part_key="all",
                staging_root=staging_root,
                lake_root=lake_root,
            )
        )

    if ctx.margin_elig_parts:
        elig_df = _compact_margin_eligibility_transitions(
            ctx.margin_elig_parts, ref_store
        )
        staged.extend(
            _stage_pair_split(
                (("ref_margin_eligibility_intervals", elig_df),),
                source_key="eq_margin_daily",
                part_key="all",
                staging_root=staging_root,
                lake_root=lake_root,
            )
        )

    total_target_rows = sum(sp.row_count for sp in staged)
    return staged, total_source_rows, total_target_rows
