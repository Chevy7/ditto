"""Vintages topology alignment: financial transition folding and macro ALFRED."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError, VintageAlignSpec
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.lake._align.spine_context import (
    AlignmentContext,
    apply_date_map_column,
    finalize_aligned_output,
    financial_effective_ann_expr,
    map_dates_strictly_after,
    validate_and_apply_partition_filter,
)
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.schemas import get_lake_schema

__all__ = ["align_macro_vintages_to_spine", "align_vintages_to_spine"]

_CONSOLIDATED_REPORT_TYPES: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 11)

_FINANCIAL_META_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "instrument_id",
        "period_end_date",
        "first_ann_date",
        "ann_date",
        "available_date",
        "statement_type",
        "report_type",
        "update_flag",
    }
)

_AUDIT_ANCHOR_COLUMNS: Final[frozenset[str]] = frozenset(
    {"_anchor_period_end", "_ttm_anchor_period_end"}
)

_TTM_CHAIN_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "revenue_ttm",
        "net_profit_ttm",
        "op_profit_ttm",
        "ocf_ttm",
        "roe_ttm",
        "roa_ttm",
        "eps_ttm",
        "deducted_net_profit_ttm",
        "fcff_ttm",
        "roe_stability_8q",
        "earnings_smoothness_8q",
        "growth_stability_8q",
    }
)

_QUARTER_MONTH_TO_INDEX: Final[dict[int, int]] = {3: 0, 6: 1, 9: 2, 12: 3}
_INDEX_TO_QUARTER_MD: Final[tuple[tuple[int, int], ...]] = (
    (3, 31),
    (6, 30),
    (9, 30),
    (12, 31),
)


def _quarter_index(period_end: date) -> int | None:
    q = _QUARTER_MONTH_TO_INDEX.get(period_end.month)
    if q is None:
        return None
    return period_end.year * 4 + q


_QUARTERS_PER_YEAR: Final[int] = 4


def _end_date_from_quarter_index(q_idx: int) -> date | None:
    if q_idx < _QUARTERS_PER_YEAR:
        return None
    year, rem = divmod(q_idx, _QUARTERS_PER_YEAR)
    month, day = _INDEX_TO_QUARTER_MD[rem]
    return date(year, month, day)


def _has_closed_ttm(row: Mapping[str, object]) -> bool:
    return any(row.get(col) is not None for col in _TTM_CHAIN_COLUMNS)


def _expand_vintage_output_columns(
    base_cols: Sequence[str],
    lags: tuple[int, ...],
) -> tuple[list[str], list[str], list[str]]:
    """Split requested columns into audit cols, value cols, and lag output names."""
    audit_cols: list[str] = []
    value_cols: list[str] = []
    for col in dict.fromkeys(base_cols):
        if col in _AUDIT_ANCHOR_COLUMNS:
            audit_cols.append(col)
        else:
            value_cols.append(col)
    out_cols: list[str] = [
        (col if lag == 0 else f"{col}_fq{lag}") for lag in lags for col in value_cols
    ]
    out_cols.extend(audit_cols)
    return audit_cols, value_cols, out_cols


@dataclass(frozen=True, slots=True)
class _VintageFoldConfig:
    value_cols: list[str]
    audit_cols: list[str]
    lags: tuple[int, ...]
    prevent_period_regression: bool
    dual_ttm_anchor: bool


def _build_vintage_snapshot_row(
    *,
    iid: int,
    av_date: date,
    state_by_period: dict[date, dict[str, object]],
    updated_periods: list[date],
    cfg: _VintageFoldConfig,
) -> dict[str, object]:
    q0 = max(state_by_period) if cfg.prevent_period_regression else max(updated_periods)
    q0_ttm: date | None = None
    if cfg.dual_ttm_anchor:
        closed = [p for p, rec in state_by_period.items() if _has_closed_ttm(rec)]
        q0_ttm = max(closed) if closed else None

    out_row: dict[str, object] = {"instrument_id": iid, "_avail_date": av_date}
    if "_anchor_period_end" in cfg.audit_cols:
        out_row["_anchor_period_end"] = q0
    if "_ttm_anchor_period_end" in cfg.audit_cols:
        out_row["_ttm_anchor_period_end"] = q0_ttm

    q0_idx = _quarter_index(q0)
    q0_ttm_idx = _quarter_index(q0_ttm) if q0_ttm is not None else None
    for lag in cfg.lags:
        target_q = (
            q0
            if lag == 0
            else (
                _end_date_from_quarter_index(q0_idx - lag)
                if q0_idx is not None
                else None
            )
        )
        target_ttm_q = (
            q0_ttm
            if lag == 0
            else (
                _end_date_from_quarter_index(q0_ttm_idx - lag)
                if q0_ttm_idx is not None
                else None
            )
        )
        rec_q = state_by_period.get(target_q) if target_q is not None else None
        rec_ttm = (
            state_by_period.get(target_ttm_q) if target_ttm_q is not None else None
        )
        for col in cfg.value_cols:
            out_name = col if lag == 0 else f"{col}_fq{lag}"
            rec = (
                rec_ttm
                if (cfg.dual_ttm_anchor and col in _TTM_CHAIN_COLUMNS)
                else rec_q
            )
            out_row[out_name] = rec.get(col) if rec is not None else None
    return out_row


def _group_vintage_rows_by_inst_avail(
    source: pl.DataFrame,
    *,
    value_cols: list[str],
    dual_ttm_anchor: bool,
) -> tuple[dict[int, dict[date, list[dict[str, object]]]], list[str]]:
    probe_and_value = list(
        dict.fromkeys(
            [
                *value_cols,
                *(
                    c
                    for c in sorted(_TTM_CHAIN_COLUMNS)
                    if dual_ttm_anchor and c in source.columns
                ),
            ]
        )
    )
    sort_cols: list[str] = ["instrument_id", "_avail_date", "period_end_date"]
    for tie in ("_eff_ann", "first_ann_date", "ann_date", "update_flag", "report_type"):
        if tie in source.columns:
            sort_cols.append(tie)

    keep_src_cols = list(
        dict.fromkeys(
            [
                "instrument_id",
                "_avail_date",
                "period_end_date",
                *(c for c in probe_and_value if c in source.columns),
            ]
        )
    )
    ordered = source.sort(sort_cols, nulls_last=False).select(keep_src_cols)

    by_inst: dict[int, dict[date, list[dict[str, object]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in ordered.iter_rows(named=True):
        av = row["_avail_date"]
        pe = row["period_end_date"]
        if isinstance(av, date) and isinstance(pe, date):
            by_inst[int(row["instrument_id"])][av].append(row)
    return by_inst, probe_and_value


def _build_vintage_transition_frame(
    source: pl.DataFrame,
    *,
    cfg: _VintageFoldConfig,
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    """Fold raw disclosures at ``(instrument_id, _avail_date)`` transition points."""
    out_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument_id": pl.Int64,
        "_avail_date": pl.Date,
        **{
            (col if lag == 0 else f"{col}_fq{lag}"): schema.get(col, pl.Float64)
            for lag in cfg.lags
            for col in cfg.value_cols
        },
        **dict.fromkeys(cfg.audit_cols, pl.Date),
    }
    if source.is_empty():
        return pl.DataFrame(schema=out_schema)

    by_inst, probe_and_value = _group_vintage_rows_by_inst_avail(
        source, value_cols=cfg.value_cols, dual_ttm_anchor=cfg.dual_ttm_anchor
    )
    folded_rows: list[dict[str, object]] = []
    for iid in sorted(by_inst):
        state_by_period: dict[date, dict[str, object]] = {}
        for av_date in sorted(by_inst[iid]):
            updated_periods: list[date] = []
            for row in by_inst[iid][av_date]:
                pe = row["period_end_date"]
                if not isinstance(pe, date):
                    continue
                updated_periods.append(pe)
                cur = state_by_period.setdefault(pe, {})
                for col in probe_and_value:
                    val = row.get(col)
                    if val is not None:
                        cur[col] = val
            if not state_by_period:
                continue
            folded_rows.append(
                _build_vintage_snapshot_row(
                    iid=iid,
                    av_date=av_date,
                    state_by_period=state_by_period,
                    updated_periods=updated_periods,
                    cfg=cfg,
                )
            )
    if not folded_rows:
        return pl.DataFrame(schema=out_schema)
    return pl.DataFrame(folded_rows, schema=out_schema).sort(
        ["instrument_id", "_avail_date"]
    )


def align_vintages_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
    *,
    vintage_spec: VintageAlignSpec | None,
) -> pl.DataFrame:
    """Align financial ``_vintages`` via transition-point pre-folding + linear ASOF."""
    if "instrument_id" not in ctx.key_cols:
        msg = (
            f"Dataset {spec.dataset_key!r} requires 'instrument_id' in "
            "EvaluationSpine.frame"
        )
        raise LakeAlignmentContractError(msg)

    schema = get_lake_schema(spec.dataset_key)
    vspec = vintage_spec or VintageAlignSpec()
    use_dual_ttm = vspec.dual_ttm_anchor and spec.dataset_key == "fin_metric_vintages"
    base_cols = (
        list(ctx.columns)
        if ctx.columns is not None
        else [
            *(c for c in schema if c not in _FINANCIAL_META_COLUMNS),
            "_anchor_period_end",
            *(("_ttm_anchor_period_end",) if use_dual_ttm else ()),
        ]
    )
    audit_cols, value_cols, expanded_out_cols = _expand_vintage_output_columns(
        base_cols, vspec.fiscal_lags
    )
    expanded_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        **schema,
        **{
            f"{col}_fq{lag}": schema.get(col, pl.Float64)
            for lag in vspec.fiscal_lags
            if lag >= 1
            for col in value_cols
        },
        "_anchor_period_end": pl.Date,
        "_ttm_anchor_period_end": pl.Date,
    }
    filtered = validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )

    if (
        spec.dataset_key == "fin_statement_vintages"
        and "report_type" in filtered.columns
    ):
        filtered = filtered.filter(
            pl.col("report_type")
            .cast(pl.Int64, strict=False)
            .is_in(list(_CONSOLIDATED_REPORT_TYPES))
        )

    with_eff = filtered.with_columns(
        financial_effective_ann_expr(filtered).alias("_eff_ann")
    ).filter(pl.col("period_end_date").is_not_null())
    if vspec.max_announcement_date is not None:
        with_eff = with_eff.filter(
            pl.col("_eff_ann").is_not_null()
            & (pl.col("_eff_ann") <= vspec.max_announcement_date)
        )
    if with_eff.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )

    if (
        "available_date" in with_eff.columns
        and with_eff.get_column("available_date").null_count() == 0
    ):
        with_avail = with_eff.with_columns(
            pl.col("available_date").cast(pl.Date).alias("_avail_date")
        ).filter(pl.col("_avail_date") <= ctx.clock.as_of_date)
    else:
        with_eff = with_eff.filter(pl.col("_eff_ann").is_not_null())
        if with_eff.is_empty():
            return finalize_aligned_output(
                ctx.spine_indexed,
                spine_height=ctx.spine_indexed.height,
                key_cols=ctx.key_cols,
                payload_cols=expanded_out_cols,
                schema=expanded_schema,
            )
        dmap = map_dates_strictly_after(
            with_eff.get_column("_eff_ann"), ctx.reference_store, exchange=ctx.exchange
        )
        with_avail = apply_date_map_column(
            with_eff, "_eff_ann", "_avail_date", dmap
        ).filter(
            pl.col("_avail_date").is_not_null()
            & (pl.col("_avail_date") <= ctx.clock.as_of_date)
        )
    cfg = _VintageFoldConfig(
        value_cols=value_cols,
        audit_cols=audit_cols,
        lags=vspec.fiscal_lags,
        prevent_period_regression=vspec.prevent_period_regression,
        dual_ttm_anchor=use_dual_ttm,
    )
    folded = _build_vintage_transition_frame(with_avail, cfg=cfg, schema=schema)
    if folded.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )
    joined = ctx.spine_indexed.sort(["instrument_id", "trade_date"]).join_asof(
        folded,
        left_on="trade_date",
        right_on="_avail_date",
        by="instrument_id",
        strategy="backward",
    )
    return finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=expanded_out_cols,
        schema=expanded_schema,
    )


def _next_open_within_clock(
    day: date,
    *,
    clock: QueryClock,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> date | None:
    try:
        nd = reference_store.first_trading_day_strictly_after(day, exchange=exchange)
    except LookupError:
        return None
    return nd if nd <= clock.as_of_date else None


def _resolve_single_cn_macro_day(
    raw_d: date,
    *,
    is_next_pre: bool,
    decision_phase: ClockPhase,
    clock: QueryClock,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> date | None:
    if is_next_pre:
        return _next_open_within_clock(
            raw_d, clock=clock, reference_store=reference_store, exchange=exchange
        )
    try:
        is_open = reference_store.is_trading_day(raw_d, exchange=exchange)
    except LookupError:
        is_open = False
    if not is_open:
        return _next_open_within_clock(
            raw_d, clock=clock, reference_store=reference_store, exchange=exchange
        )
    if QueryClock.post_close(raw_d) > clock:
        return None
    if decision_phase == ClockPhase.POST_CLOSE:
        return raw_d
    return _next_open_within_clock(
        raw_d, clock=clock, reference_store=reference_store, exchange=exchange
    )


def _compute_cn_macro_avail_dates(
    frame: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias("_avail_date"))

    next_pre_mask = pl.lit(False)
    if "source" in frame.columns:
        next_pre_mask = next_pre_mask | (pl.col("source") == "tushare:cn_schedule")
    if "indicator_code" in frame.columns:
        next_pre_mask = next_pre_mask | (
            pl.col("indicator_code") == "CN_MARGIN_BALANCE"
        )

    avail_vals = frame.get_column("available_date").to_list()
    is_next_list = frame.select(next_pre_mask.alias("_np"))["_np"].to_list()
    day_cache: dict[tuple[date, bool], date | None] = {}
    resolved: list[date | None] = []
    for raw_d, is_np in zip(avail_vals, is_next_list, strict=True):
        if not isinstance(raw_d, date):
            resolved.append(None)
            continue
        cache_key = (raw_d, bool(is_np))
        if cache_key not in day_cache:
            day_cache[cache_key] = _resolve_single_cn_macro_day(
                raw_d,
                is_next_pre=bool(is_np),
                decision_phase=ctx.decision_phase,
                clock=ctx.clock,
                reference_store=ctx.reference_store,
                exchange=ctx.exchange,
            )
        resolved.append(day_cache[cache_key])

    return frame.with_columns(pl.Series("_avail_date", resolved, dtype=pl.Date)).filter(
        pl.col("_avail_date").is_not_null()
    )


def _fold_macro_vintage_rows(
    with_avail: pl.DataFrame,
    *,
    keep_payload: list[str],
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    sort_cols = [
        c
        for c in ("_avail_date", "obs_date", "realtime_start")
        if c in with_avail.columns
    ]
    ordered = with_avail.sort(sort_cols)
    by_avail: dict[date, list[dict[str, object]]] = defaultdict(list)
    for row in ordered.iter_rows(named=True):
        av = row["_avail_date"]
        if isinstance(av, date):
            by_avail[av].append(row)

    state_by_obs: dict[date, dict[str, object]] = {}
    folded_rows: list[dict[str, object]] = []
    had_valid = False
    for av in sorted(by_avail):
        for row in by_avail[av]:
            obs = row.get("obs_date")
            if isinstance(obs, date):
                state_by_obs[obs] = row
        valid_obs = [
            obs for obs, rec in state_by_obs.items() if rec.get("value") is not None
        ]
        if valid_obs:
            latest_rec = state_by_obs[max(valid_obs)]
            out_r: dict[str, object] = {"_avail_date": av, "_matched_avail_date": av}
            for c in keep_payload:
                out_r[c] = latest_rec.get(c)
            folded_rows.append(out_r)
            had_valid = True
        elif had_valid:
            # Retracted to empty: emit explicit None transition row so ASOF clears
            folded_rows.append(
                {
                    "_avail_date": av,
                    "_matched_avail_date": av,
                    **dict.fromkeys(keep_payload),
                }
            )
            had_valid = False

    folded_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "_avail_date": pl.Date,
        "_matched_avail_date": pl.Date,
        **{c: schema.get(c, pl.Float64) for c in keep_payload},
    }
    if not folded_rows:
        return pl.DataFrame(schema=folded_schema)
    return pl.DataFrame(folded_rows, schema=folded_schema).sort("_avail_date")


def align_macro_vintages_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    """Align global macro vintage tables on deduplicated spine dates then broadcast."""
    schema = get_lake_schema(spec.dataset_key)
    filtered = validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    payload_cols = (
        list(dict.fromkeys(ctx.columns))
        if ctx.columns is not None
        else [c for c in schema if c not in set(ctx.key_cols)]
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    if (
        "indicator_code" in filtered.columns
        and filtered.get_column("indicator_code").n_unique() > 1
    ):
        msg = (
            f"Global macro dataset {spec.dataset_key!r} contains multiple "
            "indicator_code series; supply partition_filter={'indicator_code': ...} "
            "(or {'series_id': ...}) for 1:1 spine alignment"
        )
        raise LakeAlignmentContractError(msg)

    if (
        "available_date" in filtered.columns
        and filtered.get_column("available_date").null_count() == 0
    ):
        with_avail = filtered.with_columns(
            pl.col("available_date").cast(pl.Date).alias("_avail_date")
        ).filter(pl.col("_avail_date") <= ctx.clock.as_of_date)
    elif spec.visibility_rule == "us_fred_alfred":
        with_rel = filtered.with_columns(
            pl.max_horizontal(
                pl.col("obs_date").cast(pl.Date),
                pl.col("realtime_start").cast(pl.Date),
            ).alias("_eff_release")
        ).filter(pl.col("_eff_release").is_not_null())
        dmap = map_dates_strictly_after(
            with_rel.get_column("_eff_release"),
            ctx.reference_store,
            exchange=ctx.exchange,
        )
        with_avail = apply_date_map_column(
            with_rel, "_eff_release", "_avail_date", dmap
        ).filter(
            pl.col("_avail_date").is_not_null()
            & (pl.col("_avail_date") <= ctx.clock.as_of_date)
        )
    else:
        with_avail = _compute_cn_macro_avail_dates(
            filtered.filter(pl.col("available_date").is_not_null()), ctx
        )

    keep_payload = [c for c in payload_cols if c in with_avail.columns]
    folded_df = (
        _fold_macro_vintage_rows(with_avail, keep_payload=keep_payload, schema=schema)
        if not with_avail.is_empty()
        else pl.DataFrame()
    )
    if folded_df.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    unique_dates = ctx.spine_indexed.select("trade_date").unique().sort("trade_date")
    aligned_dates = unique_dates.join_asof(
        folded_df,
        left_on="trade_date",
        right_on="_avail_date",
        strategy="backward",
    )
    if spec.max_staleness is not None and keep_payload:
        max_days = spec.max_staleness.days
        fresh = pl.col("_matched_avail_date").is_not_null() & (
            (pl.col("trade_date") - pl.col("_matched_avail_date")).dt.total_days()
            <= max_days
        )
        aligned_dates = aligned_dates.with_columns(
            *[
                pl.when(fresh).then(pl.col(c)).otherwise(None).alias(c)
                for c in keep_payload
            ]
        )
    broadcast = aligned_dates.select(["trade_date", *keep_payload])
    joined = ctx.spine_indexed.join(broadcast, on="trade_date", how="left")
    return finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=schema,
    )
