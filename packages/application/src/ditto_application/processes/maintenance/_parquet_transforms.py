"""Stage 4: Zero-network Polars 27->34 table orthogonal Parquet staging transforms."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import polars as pl
from ditto_data.ingestion.fetchers.cn_macro import (
    CN_BOND_CODE_TO_RATE_VENDOR_CODE,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.store import ReferenceStore

from ditto_application.processes.maintenance._migration_contracts import (
    DataArchitectureMigrationError,
    DiscoveredPartition,
    Legacy27DatasetDef,
    StagedPartition,
)
from ditto_application.processes.maintenance._parquet_fin_and_intervals import (
    attach_next_open_date,
    attach_offset_open_date,
    compact_margin_eligibility_transitions,
    compact_security_status_transitions,
    transform_fin_metrics_ttm,
    transform_fin_statements_all,
    transform_ref_industry,
    write_staged_parquet,
)

__all__ = [
    "stage_all_34_parquet_transforms",
]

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


def _split_etf_bars_nav(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Split legacy ``etf_bars_nav_daily`` into ``etf_bar_daily`` + ``etf_nav_daily``.

    Legacy ``nav_available_date`` stored the evening publication date (``trade_date``
    for domestic ETFs, ``D+1`` for T+1 QDII ETFs), whereas canonical ``etf_nav_daily``
    stores the next open ``PRE_OPEN`` visibility date (strictly after publication).
    """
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

    if "nav_available_date" in nav_raw.columns:
        pub_expr = pl.max_horizontal(
            pl.col("trade_date").cast(pl.Date),
            pl.col("nav_available_date").cast(pl.Date),
        )
    else:
        pub_expr = pl.col("trade_date").cast(pl.Date)

    nav_with_avail = attach_next_open_date(
        nav_raw.with_columns(pub_expr.alias("_nav_pub_date")),
        "_nav_pub_date",
        ref_store,
        target_col="available_date",
        preserve_existing=False,
    ).drop("_nav_pub_date")

    if "share_available_date" not in nav_with_avail.columns:
        share_pub_expr = (
            pl.max_horizontal(
                pl.col("trade_date").cast(pl.Date),
                pl.col("share_as_of_date").cast(pl.Date),
            )
            if "share_as_of_date" in nav_with_avail.columns
            else pl.col("trade_date").cast(pl.Date)
        )
        nav_with_avail = attach_next_open_date(
            nav_with_avail.with_columns(share_pub_expr.alias("_share_pub_date")),
            "_share_pub_date",
            ref_store,
            target_col="_share_next_open",
            preserve_existing=False,
        ).drop("_share_pub_date")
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
        (
            pl.col("market").cast(pl.String).str.strip_chars().str.to_uppercase()
            == "GLOBAL"
        ).fill_null(False)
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
        gl_df = attach_next_open_date(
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
    is_bond = (
        pl.col("indicator_code").cast(pl.String).is_in(bond_codes).fill_null(False)
    )
    if "source" in raw.columns:
        is_bond = is_bond | (
            pl.col("source").cast(pl.String).str.strip_chars().str.to_lowercase()
            == "cn_bond"
        ).fill_null(False)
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
        working = attach_next_open_date(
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
    is_cmd = (
        (
            pl.col("category").cast(pl.String).str.strip_chars().str.to_lowercase()
            == "commodity"
        ).fill_null(False)
        if "category" in raw.columns
        else pl.lit(False)
    )
    fx_raw = raw.filter(~is_cmd)
    cmd_raw = raw.filter(is_cmd)

    fx_df = empty_lake_frame("fx_bar_daily")
    if not fx_raw.is_empty():
        if "instrument_id" not in fx_raw.columns and "symbol" in fx_raw.columns:
            fx_raw = _map_code_to_id(fx_raw, "symbol", code_map)
        fx_df = attach_next_open_date(
            fx_raw.unique(subset=["instrument_id", "trade_date"], keep="last"),
            "trade_date",
            ref_store,
        )

    cmd_df = empty_lake_frame("commodity_spot_bar_daily")
    if not cmd_raw.is_empty():
        if "instrument_id" not in cmd_raw.columns and "symbol" in cmd_raw.columns:
            cmd_raw = _map_code_to_id(cmd_raw, "symbol", code_map)
        cmd_df = attach_next_open_date(
            cmd_raw.unique(subset=["instrument_id", "trade_date"], keep="last"),
            "trade_date",
            ref_store,
        )
    return fx_df, cmd_df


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
        return attach_next_open_date(frame, "trade_date", ref_store)
    if target_key == "idx_constituent_weight_monthly":
        if "index_instrument_id" not in frame.columns and "index_code" in frame.columns:
            frame = _map_code_to_id(
                frame, "index_code", code_map, target_col="index_instrument_id"
            )
        return attach_next_open_date(frame, "obs_date", ref_store)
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


def _preserve_insider_disclosure_stage(raw: pl.DataFrame) -> pl.DataFrame:
    """Carry legacy ``disclosure_stage`` Chinese text into ``event_stage``."""
    if "disclosure_stage" not in raw.columns:
        return raw
    disc = (
        pl.col("disclosure_stage").cast(pl.String).str.strip_chars().replace("", None)
    )
    if "event_stage" in raw.columns:
        ev = pl.col("event_stage").cast(pl.String).str.strip_chars().replace("", None)
        return raw.with_columns(pl.coalesce(ev, disc).alias("event_stage"))
    return raw.with_columns(disc.alias("event_stage"))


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
        return attach_offset_open_date(raw, "trade_date", 2, ref_store)
    if target_key == "ref_industry_intervals":
        return transform_ref_industry(raw)
    if target_key in _EVENT_TARGET_KEYS:
        prepared = (
            _preserve_insider_disclosure_stage(raw)
            if target_key == "corp_insider_trade_events"
            else raw
        )
        return enrich_event_lifecycle_columns(
            target_key, prepared, reference_store=ref_store
        )
    return raw


def _split_margin_rows(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Split ``eq_margin_daily`` into balance rows and active eligibility keys.

    Honors explicit ``is_margin_eligible=False``; on ``trade_date``s with explicit
    ``margin_secs`` coverage (any non-null ``is_margin_eligible``), uses explicit
    eligibility rather than inferring eligibility from residual unwinding balances.
    """
    if raw.is_empty():
        return empty_lake_frame("eq_margin_daily"), pl.DataFrame()

    has_balance = pl.lit(False)
    for col in _MARGIN_BALANCE_COLUMNS:
        if col in raw.columns:
            has_balance = has_balance | pl.col(col).is_not_null()

    if "is_margin_eligible" in raw.columns:
        elig_col = pl.col("is_margin_eligible").cast(pl.Boolean)
        date_has_explicit = elig_col.is_not_null().any().over("trade_date")
        is_elig = (
            pl.when(elig_col.is_not_null())
            .then(elig_col)
            .when(date_has_explicit)
            .then(pl.lit(False))
            .otherwise(has_balance)
            .fill_null(False)
        )
    else:
        is_elig = has_balance.fill_null(False)

    elig_keys = raw.filter(is_elig).select("instrument_id", "trade_date")
    balance_rows = raw.filter(has_balance)
    margin_df = (
        attach_next_open_date(balance_rows, "trade_date", ref_store)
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
                write_staged_parquet(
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
            write_staged_parquet(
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
    discovered: list[DiscoveredPartition],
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

    for item in discovered:
        if item.entry.old_key == "fin_statements_pit":
            fin_statement_files.append(item.path)
            continue
        if item.entry.old_key == "fin_metrics_ttm":
            fin_metrics_path = item.path
            continue
        raw = pl.read_parquet(item.path)
        total_source_rows += raw.height
        staged.extend(_stage_one_partition(item.entry, item.partition_key, raw, ctx))

    stmt_staged, all_statements, stmt_src_rows = transform_fin_statements_all(
        fin_statement_files,
        ref_store,
        staging_root=staging_root,
        lake_root=lake_root,
    )
    total_source_rows += stmt_src_rows
    staged.extend(stmt_staged)

    metrics_df, metrics_src_rows = transform_fin_metrics_ttm(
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
        status_df = compact_security_status_transitions(ctx.status_parts, ref_store)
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
        elig_df = compact_margin_eligibility_transitions(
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
