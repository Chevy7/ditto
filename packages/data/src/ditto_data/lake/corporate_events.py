"""Pure Tier 1 Lake corporate-event transforms shared by ingestion and query layers."""

from __future__ import annotations

from datetime import date
from typing import Final

import polars as pl

__all__ = [
    "aggregate_share_float_by_unlock_date",
    "classify_and_dedup_repurchases",
    "filter_implemented_etf_dividends",
]

_REPURCHASE_PLAN_STAGES: Final[frozenset[str]] = frozenset(
    {"预案", "董事会预案", "股东大会通过"}
)
_REPURCHASE_ACTUAL_STAGES: Final[frozenset[str]] = frozenset({"实施", "完成", "实施中"})
_NULL_EXP_ROUND_GAP_DAYS: Final[int] = 180
_ETF_DIV_DEDUP_KEYS: Final[tuple[str, ...]] = ("instrument_id", "ann_date", "ex_date")


def aggregate_share_float_by_unlock_date(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Aggregate ``corp_share_unlock_events`` by ``(instrument_id, unlock_date)``.

    Per ``local-214`` D3: unlocks for multiple shareholders on the same date are
    stored individually in the Lake PK, while downstream risk/calendar/alert
    consumers sum ``unlock_shares`` and ``unlock_share_ratio`` per ``(instrument_id,
    unlock_date)`` to display total unlock pressure.
    """
    if frame.is_empty():
        return frame
    cols = set(frame.columns)
    sort_cols = [c for c in ("instrument_id", "unlock_date", "ann_date") if c in cols]
    aggs: list[pl.Expr] = [
        (
            pl.col("ticker").drop_nulls().first().alias("ticker")
            if "ticker" in cols
            else pl.lit(None, dtype=pl.String).alias("ticker")
        ),
        (
            pl.col("ann_date").drop_nulls().max().alias("ann_date")
            if "ann_date" in cols
            else pl.lit(None, dtype=pl.Date).alias("ann_date")
        ),
        (
            pl.when(pl.col("unlock_shares").is_not_null().any())
            .then(pl.col("unlock_shares").sum())
            .otherwise(None)
            .cast(pl.Float64)
            .alias("unlock_shares")
            if "unlock_shares" in cols
            else pl.lit(None, dtype=pl.Float64).alias("unlock_shares")
        ),
        (
            pl.when(pl.col("unlock_share_ratio").is_not_null().any())
            .then(pl.col("unlock_share_ratio").sum())
            .otherwise(None)
            .cast(pl.Float64)
            .alias("unlock_share_ratio")
            if "unlock_share_ratio" in cols
            else pl.lit(None, dtype=pl.Float64).alias("unlock_share_ratio")
        ),
        (
            pl.col("holder_name")
            .cast(pl.String)
            .drop_nulls()
            .unique(maintain_order=True)
            .str.join("、")
            .alias("holder_name")
            if "holder_name" in cols
            else pl.lit(None, dtype=pl.String).alias("holder_name")
        ),
        (
            pl.col("share_type")
            .cast(pl.String)
            .drop_nulls()
            .unique(maintain_order=True)
            .str.join("、")
            .alias("share_type")
            if "share_type" in cols
            else pl.lit(None, dtype=pl.String).alias("share_type")
        ),
    ]
    return (
        frame.sort(sort_cols)
        .group_by(["instrument_id", "unlock_date"], maintain_order=True)
        .agg(aggs)
        .select(
            "instrument_id",
            "ticker",
            "ann_date",
            "unlock_date",
            "unlock_shares",
            "unlock_share_ratio",
            "holder_name",
            "share_type",
        )
    )


def _dedup_null_exp_actual_repurchases(rows: pl.DataFrame) -> pl.DataFrame:
    """
    Deduplicate cumulative ``actual`` rows with null ``expiration_date`` per round.

    Within each instrument sorted ascending by progress date, a new round starts
    whenever the previous row was already marked ``完成`` or the gap between
    consecutive announcements exceeds 180 days; only the latest row per round is
    kept so distinct historical buyback rounds never collapse into one row.
    """
    if rows.is_empty():
        return rows
    ordered = rows.sort(
        ["instrument_id", "_progress_date", "ann_date"],
        descending=[False, False, False],
        nulls_last=True,
    )
    round_ids: list[int] = []
    cur_round = 0
    prev_inst: int | None = None
    prev_date: date | None = None
    prev_done = False

    for row in ordered.select(
        "instrument_id", "_progress_date", "ann_date", "stage"
    ).iter_rows(named=True):
        inst = int(row["instrument_id"])
        prog = (
            row["_progress_date"] if isinstance(row["_progress_date"], date) else None
        )
        ann = row["ann_date"] if isinstance(row["ann_date"], date) else None
        eff_date = prog or ann
        stage_str = str(row["stage"] or "").strip()

        is_new_round = (
            prev_inst != inst
            or prev_done
            or (
                prev_date is not None
                and eff_date is not None
                and (eff_date - prev_date).days > _NULL_EXP_ROUND_GAP_DAYS
            )
        )
        if is_new_round:
            cur_round += 1

        round_ids.append(cur_round)
        prev_inst = inst
        prev_date = eff_date
        prev_done = stage_str == "完成"

    return (
        ordered.with_columns(pl.Series("_null_exp_round", round_ids, dtype=pl.Int64))
        .sort(
            ["_null_exp_round", "_progress_date", "ann_date"],
            descending=[False, True, True],
            nulls_last=True,
        )
        .unique(subset=["_null_exp_round"], keep="first", maintain_order=True)
        .drop("_null_exp_round")
    )


def classify_and_dedup_repurchases(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Distinguish buyback plans from actual execution & deduplicate cumulative rows.

    Per ``local-214`` D3:
    - Tags ``repurchase_stage`` as ``"plan"`` (``预案/董事会预案/股东大会通过``),
      ``"actual"`` (``实施/完成/实施中``), or ``"other"``.
    - For ``"actual"`` rows with non-null ``expiration_date``, keeps only the latest
      ``(cutoff_date, ann_date)`` row per ``(instrument_id, expiration_date)``.
    - For ``"actual"`` rows with null ``expiration_date``, partitions rounds by
      ``stage == "完成"`` or >180-day gaps so separate historical buyback rounds
      are preserved instead of collapsing to a single row.
    """
    if frame.is_empty():
        return frame.with_columns(pl.Series("repurchase_stage", [], dtype=pl.String))
    stage_clean = pl.col("stage").cast(pl.String).fill_null("").str.strip_chars()
    tagged = frame.with_columns(
        pl.when(stage_clean.is_in(list(_REPURCHASE_PLAN_STAGES)))
        .then(pl.lit("plan"))
        .when(stage_clean.is_in(list(_REPURCHASE_ACTUAL_STAGES)))
        .then(pl.lit("actual"))
        .otherwise(pl.lit("other"))
        .alias("repurchase_stage")
    )
    actual_rows = tagged.filter(pl.col("repurchase_stage") == "actual")
    non_actual_rows = tagged.filter(pl.col("repurchase_stage") != "actual")
    if actual_rows.is_empty():
        return non_actual_rows

    actual_with_prog = actual_rows.with_columns(
        pl.coalesce("cutoff_date", "ann_date").alias("_progress_date")
    )
    dated_actual = actual_with_prog.filter(pl.col("expiration_date").is_not_null())
    null_exp_actual = actual_with_prog.filter(pl.col("expiration_date").is_null())

    dedup_parts: list[pl.DataFrame] = []
    if not dated_actual.is_empty():
        dedup_parts.append(
            dated_actual.sort(
                ["instrument_id", "expiration_date", "_progress_date", "ann_date"],
                descending=[False, False, True, True],
                nulls_last=True,
            ).unique(
                subset=["instrument_id", "expiration_date"],
                keep="first",
                maintain_order=True,
            )
        )
    if not null_exp_actual.is_empty():
        dedup_parts.append(_dedup_null_exp_actual_repurchases(null_exp_actual))

    deduped_actual = (
        pl.concat(dedup_parts, how="vertical").drop("_progress_date")
        if dedup_parts
        else actual_rows.head(0)
    )
    if non_actual_rows.is_empty():
        return deduped_actual.sort(
            ["ann_date", "instrument_id"], descending=[True, False]
        )
    return pl.concat([non_actual_rows, deduped_actual], how="vertical").sort(
        ["ann_date", "instrument_id"], descending=[True, False]
    )


def filter_implemented_etf_dividends(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Keep implemented ``etf_dividend_events`` rows and deduplicate legacy null ``stage``.

    - Treats blank strings as null and keeps rows with ``stage == "实施"`` or
      legacy ``stage is None`` (excluding proposal rows like ``"预案"``).
    - When both a legacy ``stage=None`` row and a refreshed ``stage="实施"``
      row exist for the same ``(instrument_id, ann_date, ex_date)``, keeps only
      the ``"实施"`` row so downstream backtests never double-pay cash dividends.
    """
    if frame.is_empty() or "stage" not in frame.columns:
        return frame
    norm_stage = pl.col("stage").cast(pl.String).str.strip_chars().replace("", None)
    filtered = frame.with_columns(norm_stage.alias("_norm_stage")).filter(
        pl.col("_norm_stage").is_null() | (pl.col("_norm_stage") == "实施")
    )
    if filtered.is_empty():
        return filtered.drop("_norm_stage")

    if all(col in filtered.columns for col in _ETF_DIV_DEDUP_KEYS):
        dedup_keys = list(_ETF_DIV_DEDUP_KEYS)
        filtered = (
            filtered.with_columns(
                pl.col("_norm_stage").is_null().alias("_is_legacy_stage")
            )
            .sort(
                [*dedup_keys, "_is_legacy_stage"],
                descending=[False, False, False, False],
            )
            .unique(subset=dedup_keys, keep="first", maintain_order=True)
            .drop("_is_legacy_stage")
        )
    return filtered.drop("_norm_stage")
