"""Stage 4 helpers: Parquet writer, PIT calendar mapping, financials & SCD2."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import polars as pl
from ditto_data.lake.contracts import build_parquet_lineage_metadata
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

from ditto_application.processes.maintenance._migration_contracts import (
    StagedPartition,
    sha256_file,
)

__all__ = [
    "attach_next_open_date",
    "attach_offset_open_date",
    "compact_margin_eligibility_transitions",
    "compact_security_status_transitions",
    "next_open_day",
    "offset_open_days",
    "transform_fin_metrics_ttm",
    "transform_fin_statements_all",
    "transform_ref_industry",
    "write_staged_parquet",
]

_WEEKEND_WEEKDAY: Final[int] = 5


def next_open_day(day: date, ref_store: ReferenceStore) -> date:
    """Return first SSE trading day strictly after ``day`` (weekday fallback)."""
    try:
        return ref_store.first_trading_day_strictly_after(day, exchange="SSE")
    except LookupError:
        cur = day + timedelta(days=1)
        while cur.weekday() >= _WEEKEND_WEEKDAY:
            cur += timedelta(days=1)
        return cur


def offset_open_days(day: date, offset: int, ref_store: ReferenceStore) -> date:
    """Return SSE trading day offset by ``offset`` sessions (weekday fallback)."""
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


def attach_next_open_date(
    frame: pl.DataFrame,
    source_col: str,
    ref_store: ReferenceStore,
    *,
    target_col: str = "available_date",
    preserve_existing: bool = False,
) -> pl.DataFrame:
    """Attach ``first_trading_day_strictly_after(source_col)`` into ``target_col``."""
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
    day_map = {d: next_open_day(d, ref_store) for d in unique_days}
    if preserve_existing and target_col in frame.columns:
        mapped = _map_date_column(frame, source_col, "_derived_avail", day_map)
        return mapped.with_columns(
            pl.coalesce(pl.col(target_col).cast(pl.Date), pl.col("_derived_avail"))
            .cast(pl.Date)
            .alias(target_col)
        ).drop("_derived_avail")
    return _map_date_column(frame, source_col, target_col, day_map)


def attach_offset_open_date(
    frame: pl.DataFrame,
    source_col: str,
    offset: int,
    ref_store: ReferenceStore,
    *,
    target_col: str = "available_date",
) -> pl.DataFrame:
    """Attach ``offset_trading_days(source_col, offset)`` into ``target_col``."""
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
    day_map = {d: offset_open_days(d, offset, ref_store) for d in unique_days}
    return _map_date_column(frame, source_col, target_col, day_map)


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


def write_staged_parquet(
    dataset_key: str,
    source_dataset_key: str,
    partition_key: str,
    frame: pl.DataFrame,
    *,
    staging_root: Path,
    lake_root: Path,
) -> StagedPartition:
    """Validate, align, stamp footer lineage, and write one staged Parquet file."""
    aligned = validate_and_align_frame(dataset_key, frame)
    spec = get_lake_dataset_spec(dataset_key)
    final_path = spec.partition_path(lake_root, partition_key)
    rel_path = final_path.relative_to(lake_root)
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
    return StagedPartition(
        dataset_key=dataset_key,
        source_dataset_key=source_dataset_key,
        partition_key=partition_key,
        staged_path=staged_path,
        final_path=final_path,
        row_count=aligned.height,
        checksum_sha256=sha256_file(staged_path),
        latest_business_date=_extract_max_business_date(dataset_key, aligned),
    )


def compact_security_status_transitions(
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


def compact_margin_eligibility_transitions(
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

    entries = indexed.filter(
        pl.col("_prev_idx").is_null() | (pl.col("_day_idx") > pl.col("_prev_idx") + 1)
    ).select(
        pl.col("instrument_id"),
        pl.col("trade_date"),
        pl.lit(True, dtype=pl.Boolean).alias("is_margin_buy_eligible"),
        pl.lit(True, dtype=pl.Boolean).alias("is_short_sell_eligible"),
    )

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


def transform_ref_industry(raw: pl.DataFrame) -> pl.DataFrame:
    """Convert legacy industry intervals into ``sw_2014`` + ``sw_2021`` + ``sw_pit``."""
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
    sw2014_part = working.filter(pl.col("effective_from") < SW_2021_CUTOVER_DATE)
    return build_sw_pit_industry_intervals(
        sw_2014_frame=sw2014_part,
        sw_2021_frame=working,
    )


def transform_fin_statements_all(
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
    with_avail = attach_next_open_date(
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
            write_staged_parquet(
                "fin_statement_vintages",
                "fin_statements_pit",
                str(yr),
                sub,
                staging_root=staging_root,
                lake_root=lake_root,
            )
        )
    return staged, aligned, total_source_rows


def _build_statement_update_flag_lookup(all_statements: pl.DataFrame) -> pl.DataFrame:
    if all_statements.is_empty():
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "period_end_date": pl.Date,
                "ann_date": pl.Date,
                "_stmt_update_flag": pl.Int64,
            }
        )
    return (
        all_statements.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("period_end_date").cast(pl.Date),
            pl.col("ann_date").cast(pl.Date),
            pl.col("update_flag")
            .cast(pl.Int64)
            .fill_null(0)
            .alias("_stmt_update_flag"),
        )
        .drop_nulls(subset=["instrument_id", "period_end_date", "ann_date"])
        .group_by(["instrument_id", "period_end_date", "ann_date"])
        .agg(pl.col("_stmt_update_flag").max().alias("_stmt_update_flag"))
    )


def transform_fin_metrics_ttm(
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

    has_old_avail = "available_date" in raw.columns
    working = raw.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("period_end_date").cast(pl.Date),
        pl.col("first_ann_date").cast(pl.Date),
        pl.col("ann_date").cast(pl.Date),
        (
            pl.col("available_date").cast(pl.Date).alias("_old_avail")
            if has_old_avail
            else pl.lit(None, dtype=pl.Date).alias("_old_avail")
        ),
    )
    # Disambiguate weekend-to-Monday initial filings (update_flag=0, first_ann=Sat,
    # ann_date=Mon == next_open(Sat)) from true restatements so fin_metric_vintages
    # maintains 100% available_date parity with fin_statement_vintages.
    working = attach_next_open_date(
        working,
        "first_ann_date",
        ref_store,
        target_col="_next_open_from_first",
        preserve_existing=False,
    )
    stmt_flags = _build_statement_update_flag_lookup(all_statements)
    working = working.join(
        stmt_flags,
        on=["instrument_id", "period_end_date", "ann_date"],
        how="left",
    )
    is_restatement = (
        pl.col("first_ann_date").is_not_null()
        & pl.col("ann_date").is_not_null()
        & (pl.col("ann_date") > pl.col("first_ann_date"))
        & pl.col("_old_avail").is_not_null()
        & (pl.col("_old_avail") >= pl.col("ann_date"))
        & (
            (pl.col("_stmt_update_flag") == 1).fill_null(False)
            | (
                pl.col("_stmt_update_flag").is_null()
                & (pl.col("ann_date") != pl.col("_next_open_from_first")).fill_null(
                    True
                )
            )
        )
    )
    eff_ann = (
        pl.when(is_restatement)
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce(pl.col("first_ann_date"), pl.col("ann_date")))
    )
    working = working.with_columns(eff_ann.alias("_eff_ann_date"))
    with_strict_avail = attach_next_open_date(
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
        "_next_open_from_first",
        "_stmt_update_flag",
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
