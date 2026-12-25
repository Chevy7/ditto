"""Incremental financial raw window, recent periods & TTM updates."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _instrument_lookup_df,
    _query_range_with_bisection,
    _safe_query,
    resolve_equity_instrument_ids,
)
from ditto_data.ingestion.fetchers.financials import (
    _BALANCESHEET_VALUE_MAP,
    _BALANCESHEET_VIP_FIELDS,
    _CASHFLOW_VALUE_MAP,
    _CASHFLOW_VIP_FIELDS,
    _FINA_INDICATOR_VIP_FIELDS,
    _FINANCIAL_RAW_NUMERIC_COLS,
    _FINANCIAL_REPORT_TYPES,
    _INCOME_VALUE_MAP,
    _INCOME_VIP_FIELDS,
    _attach_statement_available_date,
    _normalize_fina_indicator_parts,
    _statement_frame,
)
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.models.disclosure_windows import (
    DISCLOSURE_PERIOD_WINDOW,
    recent_quarter_ends,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "TtmIncrementalOptions",
    "fetch_equity_financial_raw_recent_periods",
    "fetch_equity_financial_raw_window",
    "fetch_equity_financial_ttm_incremental",
]


def _record_backfilled_null_erasures(
    joined: pl.DataFrame,
    *,
    numeric_cols: Sequence[str],
    catalog_store: LakeCatalogStore | None,
) -> None:
    if catalog_store is None:
        return
    erased_mask = pl.any_horizontal(
        [
            pl.col(f"{col}_new").is_null() & pl.col(f"{col}_old").is_not_null()
            for col in numeric_cols
        ]
    )
    erased_rows = joined.filter(erased_mask)
    if erased_rows.is_empty():
        return
    for row in erased_rows.iter_rows(named=True):
        backfilled_cols = [
            col
            for col in numeric_cols
            if row.get(f"{col}_new") is None and row.get(f"{col}_old") is not None
        ]
        iid = row.get("instrument_id")
        td = row.get("first_ann_date")
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="fin_statement_vintages",
                trade_date=td if isinstance(td, date) else None,
                instrument_id=int(iid) if isinstance(iid, int) else None,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="FINANCIAL_NULL_ERASE_BACKFILLED",
                reason=(
                    "Restatement NULL fields backfilled from persisted lake "
                    f"disclosure: {', '.join(backfilled_cols)}"
                ),
                disposition="open",
            )
        )


def _coalesce_incoming_financial_raw_with_lake(
    lake_reader: LakePartitionReader | None,
    incoming: pl.DataFrame,
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Backfill NULL numeric columns on incoming disclosures from persisted lake rows.

    Per ``local-215`` D1.1:
    1. ``incoming`` MUST already have ``first_ann_date`` aligned to the effective
       disclosure anchor ``eff_ann_date``.
    2. Loads overlapping persisted partitions covering ``eff_ann_date.dt.year()``
       (and prior partitions up to ``max(year)`` for cross-year restatements of
       the same ``(instrument_id, period_end_date, statement_type, report_type)``).
    3. Applies causal field-level ``pl.coalesce(col_new, col_old)`` against the
       latest persisted row with ``old.first_ann_date <= new.first_ann_date`` so a
       single-column restatement never erases unchanged columns to ``NULL``.
    """
    if lake_reader is None or incoming.is_empty():
        return incoming
    date_anchor_col = (
        "available_date" if "available_date" in incoming.columns else "first_ann_date"
    )
    incoming_years = {
        int(y)
        for y in incoming.get_column(date_anchor_col)
        .dt.year()
        .drop_nulls()
        .unique()
        .to_list()
    }
    if not incoming_years:
        return incoming
    max_year = max(incoming_years)
    available_years = [
        part
        for part in lake_reader.list_partitions("fin_statement_vintages")
        if part.isdigit() and int(part) <= max_year
    ]
    if not available_years:
        return incoming

    group_cols = ["instrument_id", "period_end_date", "statement_type", "report_type"]
    incoming_groups = incoming.select(group_cols).unique()
    parts: list[pl.DataFrame] = []
    for year_key in sorted(available_years):
        part = lake_reader.read_partition("fin_statement_vintages", year_key)
        if part.is_empty():
            continue
        if "report_type" not in part.columns:
            part = part.with_columns(pl.lit(1, dtype=pl.Int64).alias("report_type"))
        matched = part.join(incoming_groups, on=group_cols, how="semi")
        if not matched.is_empty():
            parts.append(matched)
    if not parts:
        return incoming

    old_all = pl.concat(parts, how="diagonal_relaxed").with_columns(
        pl.coalesce(["first_ann_date", "ann_date"]).alias("_old_eff_ann")
    )
    numeric_cols = [
        col
        for col in _FINANCIAL_RAW_NUMERIC_COLS
        if col in incoming.columns and col in old_all.columns
    ]
    if not numeric_cols:
        return incoming

    old_ffilled = (
        old_all.sort([*group_cols, "_old_eff_ann", "update_flag"])
        .with_columns(
            *(
                pl.col(col).forward_fill().over(group_cols).alias(col)
                for col in numeric_cols
            )
        )
        .unique(subset=[*group_cols, "_old_eff_ann"], keep="last")
        .select(
            *group_cols,
            "_old_eff_ann",
            *(pl.col(col).alias(f"{col}_old") for col in numeric_cols),
        )
        .sort([*group_cols, "_old_eff_ann"])
    )

    staged_new = incoming.sort([*group_cols, "first_ann_date"]).rename(
        {col: f"{col}_new" for col in numeric_cols}
    )
    joined = staged_new.join_asof(
        old_ffilled,
        left_on="first_ann_date",
        right_on="_old_eff_ann",
        by=group_cols,
        strategy="backward",
    )
    _record_backfilled_null_erasures(
        joined, numeric_cols=numeric_cols, catalog_store=catalog_store
    )
    coalesce_exprs = [
        pl.coalesce(pl.col(f"{col}_new"), pl.col(f"{col}_old")).alias(col)
        for col in numeric_cols
    ]
    drop_cols = [
        "_old_eff_ann",
        *(f"{col}_new" for col in numeric_cols),
        *(f"{col}_old" for col in numeric_cols),
    ]
    return joined.with_columns(coalesce_exprs).drop(drop_cols)


def _align_and_dedup_financial_raw(
    raw_parts: list[pl.DataFrame],
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    end_date: date,
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    if not raw_parts:
        return empty_lake_frame("fin_statement_vintages")

    raw_joined = pl.concat(raw_parts, how="diagonal_relaxed").with_columns(
        pl.coalesce("first_ann_date", "ann_date").alias("first_ann_date"),
        pl.coalesce("ann_date", "first_ann_date").alias("ann_date"),
    )
    eff_ann = (
        pl.when(
            (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce("first_ann_date", "ann_date"))
    )
    aligned_dates = (
        raw_joined.with_columns(eff_ann.alias("first_ann_date"))
        .drop_nulls(subset=["ts_code", "period_end_date", "first_ann_date"])
        .filter(pl.col("first_ann_date") <= end_date)
    )
    joined = resolve_equity_instrument_ids(
        aligned_dates,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="fin_statement_vintages",
    )
    if joined.is_empty():
        return empty_lake_frame("fin_statement_vintages")
    joined = joined.drop("ts_code")

    incoming_dedup = deduplicate_financial_disclosures(
        joined,
        catalog_store=catalog_store,
        dataset_key="fin_statement_vintages",
        include_statement_type=True,
        include_report_type=True,
    ).frame
    coalesced = _coalesce_incoming_financial_raw_with_lake(
        lake_reader, incoming_dedup, catalog_store=catalog_store
    )
    return _attach_statement_available_date(coalesced, reference_store=reference_store)


def fetch_equity_financial_raw_window(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    lake_reader: LakePartitionReader | None = None,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> pl.DataFrame:
    """Fetch VIP income/balance/cashflow (report_type 1/5/4) in ``[start, end]``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statement_vintages")

    raw_parts: list[pl.DataFrame] = []
    for report_type in report_types:
        inc = _query_range_with_bisection(
            client,
            "income_vip",
            _INCOME_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not inc.is_empty():
            if "report_type" not in inc.columns:
                inc = inc.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(inc, "income", value_map=_INCOME_VALUE_MAP)
            )
        bs = _query_range_with_bisection(
            client,
            "balancesheet_vip",
            _BALANCESHEET_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not bs.is_empty():
            if "report_type" not in bs.columns:
                bs = bs.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(bs, "balance", value_map=_BALANCESHEET_VALUE_MAP)
            )
        cf = _query_range_with_bisection(
            client,
            "cashflow_vip",
            _CASHFLOW_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not cf.is_empty():
            if "report_type" not in cf.columns:
                cf = cf.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(cf, "cashflow", value_map=_CASHFLOW_VALUE_MAP)
            )

    return _align_and_dedup_financial_raw(
        raw_parts,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        end_date=end_date,
        lake_reader=lake_reader,
    )


def fetch_equity_financial_raw_recent_periods(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    period_count: int = DISCLOSURE_PERIOD_WINDOW,
    lake_reader: LakePartitionReader | None = None,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> pl.DataFrame:
    """
    Monthly wave 8-period rescan capturing cross-year retroactive restatements.

    Per ``local-215`` D1.1: queries ``income_vip``, ``balancesheet_vip``, and
    ``cashflow_vip`` explicitly by the trailing ``period_count`` (default 8)
    quarter-end ``period`` values across ``report_type`` in ``("1", "5", "4")``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statement_vintages")

    periods = recent_quarter_ends(target_date.isoformat(), count=max(1, period_count))
    raw_parts: list[pl.DataFrame] = []
    for period in periods:
        for report_type in report_types:
            inc = _safe_query(
                client,
                "income_vip",
                _INCOME_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not inc.is_empty():
                if "report_type" not in inc.columns:
                    inc = inc.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(inc, "income", value_map=_INCOME_VALUE_MAP)
                )
            bs = _safe_query(
                client,
                "balancesheet_vip",
                _BALANCESHEET_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not bs.is_empty():
                if "report_type" not in bs.columns:
                    bs = bs.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(bs, "balance", value_map=_BALANCESHEET_VALUE_MAP)
                )
            cf = _safe_query(
                client,
                "cashflow_vip",
                _CASHFLOW_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not cf.is_empty():
                if "report_type" not in cf.columns:
                    cf = cf.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(cf, "cashflow", value_map=_CASHFLOW_VALUE_MAP)
                )

    return _align_and_dedup_financial_raw(
        raw_parts,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        end_date=target_date,
        lake_reader=lake_reader,
    )


def _load_all_financial_raw_from_lake(
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    if lake_reader is None:
        return pl.DataFrame()
    parts = [
        lake_reader.read_partition("fin_statement_vintages", part_key)
        for part_key in lake_reader.list_partitions("fin_statement_vintages")
    ]
    non_empty = [df for df in parts if not df.is_empty()]
    if not non_empty:
        return pl.DataFrame()
    return pl.concat(non_empty, how="diagonal_relaxed")


def _load_existing_ttm_prior_ids(
    lake_reader: LakePartitionReader | None,
    *,
    window_start: date,
) -> set[int]:
    if lake_reader is None:
        return set()
    if "all" not in lake_reader.list_partitions("fin_metric_vintages"):
        return set()
    existing = lake_reader.read_partition("fin_metric_vintages", "all")
    if existing.is_empty() or "instrument_id" not in existing.columns:
        return set()
    eff_ann = pl.coalesce("first_ann_date", "ann_date")
    prior = existing.filter(eff_ann < window_start)
    if prior.is_empty():
        return set()
    return {int(iid) for iid in prior["instrument_id"].drop_nulls().unique().to_list()}


_FINA_INDICATOR_INCREMENTAL_PERIODS: Final[int] = 12


def _fetch_trailing_fina_indicator(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    target_date: date,
    period_count: int = _FINA_INDICATOR_INCREMENTAL_PERIODS,
) -> pl.DataFrame:
    """Fetch >=12 trailing report periods of VIP fina_indicator (PIT <= target)."""
    periods = recent_quarter_ends(
        target_date.isoformat(),
        count=max(_FINA_INDICATOR_INCREMENTAL_PERIODS, period_count),
    )
    parts: list[pl.DataFrame] = []
    for period in periods:
        raw = client.query(
            api_name="fina_indicator_vip",
            fields=_FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not raw.is_empty():
            parts.append(raw)
    fina_df = _normalize_fina_indicator_parts(
        parts, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )
    if fina_df.is_empty():
        return fina_df
    return fina_df.filter(pl.col("ann_date") <= target_date)


def _filter_affected_financial_raw(
    lake_raw: pl.DataFrame,
    fina_df: pl.DataFrame,
    *,
    window_start: date,
    target_date: date,
) -> tuple[pl.DataFrame, set[int]]:
    eff_ann = (
        pl.when(
            (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce("first_ann_date", "ann_date"))
        if "update_flag" in lake_raw.columns
        else pl.coalesce("first_ann_date", "ann_date")
    )
    asof_raw = lake_raw.filter(eff_ann <= target_date)
    in_win = asof_raw.filter(eff_ann >= window_start)
    affected_ids: set[int] = {
        int(iid) for iid in in_win["instrument_id"].drop_nulls().unique().to_list()
    }
    if not fina_df.is_empty():
        fina_in_win = fina_df.filter(
            (pl.col("ann_date") >= window_start) & (pl.col("ann_date") <= target_date)
        )
        affected_ids.update(
            int(iid)
            for iid in fina_in_win["instrument_id"].drop_nulls().unique().to_list()
        )
    if not affected_ids:
        return asof_raw.head(0), set()
    return (
        asof_raw.filter(pl.col("instrument_id").is_in(list(affected_ids))),
        affected_ids,
    )


@dataclass(frozen=True, slots=True)
class TtmIncrementalOptions:
    """Lookback and rebuild scope options for incremental TTM computation."""

    lookback_days: int = 14
    period_count: int = _FINA_INDICATOR_INCREMENTAL_PERIODS
    rebuild_all: bool = False


def fetch_equity_financial_ttm_incremental(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    lake_reader: LakePartitionReader | None = None,
    options: TtmIncrementalOptions | None = None,
) -> pl.DataFrame:
    """Incrementally rebuild causal PIT TTM rows for recently announced instruments."""
    opts = options or TtmIncrementalOptions()
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_metric_vintages")

    window_start = target_date - timedelta(days=opts.lookback_days)
    fina_df = _fetch_trailing_fina_indicator(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        target_date=target_date,
        period_count=opts.period_count,
    )

    lake_raw = _load_all_financial_raw_from_lake(lake_reader)
    if lake_raw.is_empty():
        lake_raw = fetch_equity_financial_raw_window(
            client=client,
            reference_store=reference_store,
            catalog_store=catalog_store,
            start_date=window_start,
            end_date=target_date,
            lake_reader=lake_reader,
        )
    if lake_raw.is_empty():
        return empty_lake_frame("fin_metric_vintages")

    if opts.rebuild_all:
        eff_ann = (
            pl.when(
                (pl.col("update_flag") == 1)
                & pl.col("first_ann_date").is_not_null()
                & pl.col("ann_date").is_not_null()
                & (pl.col("ann_date") > pl.col("first_ann_date"))
            )
            .then(pl.col("ann_date"))
            .otherwise(pl.coalesce("first_ann_date", "ann_date"))
            if "update_flag" in lake_raw.columns
            else pl.coalesce("first_ann_date", "ann_date")
        )
        raw_subset = lake_raw.filter(eff_ann <= target_date)
        affected_ids = {
            int(iid)
            for iid in raw_subset["instrument_id"].drop_nulls().unique().to_list()
        }
    else:
        raw_subset, affected_ids = _filter_affected_financial_raw(
            lake_raw,
            fina_df,
            window_start=window_start,
            target_date=target_date,
        )
    if raw_subset.is_empty():
        return empty_lake_frame("fin_metric_vintages")

    fina_subset = (
        fina_df.filter(pl.col("instrument_id").is_in(list(affected_ids)))
        if not fina_df.is_empty()
        else pl.DataFrame()
    )
    rebuilt = build_financial_ttm(
        raw_subset,
        fina_indicator=fina_subset if not fina_subset.is_empty() else None,
        reference_store=reference_store,
    ).frame
    if rebuilt.is_empty():
        return empty_lake_frame("fin_metric_vintages")

    if opts.rebuild_all:
        return rebuilt

    prior_ttm_ids = _load_existing_ttm_prior_ids(lake_reader, window_start=window_start)
    if prior_ttm_ids:
        eff_ann = pl.coalesce("first_ann_date", "ann_date")
        rebuilt = rebuilt.filter(
            (~pl.col("instrument_id").is_in(list(prior_ttm_ids)))
            | (eff_ann >= window_start)
        )
    return rebuilt
