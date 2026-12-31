"""Pure Tier 1 Lake corporate-event transforms shared by ingestion and query layers."""

from __future__ import annotations

from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.lake.calendar_fallback import next_trading_day_with_fallback
from ditto_data.lake.holder_trade import classify_holder_trade_stage

__all__ = [
    "OPEN_ENDED_EVENT_SENTINEL",
    "UNLOCK_DAY_DISPUTED",
    "active_event_versions",
    "active_unlock_versions",
    "aggregate_share_float_by_unlock_date",
    "classify_and_dedup_repurchases",
    "enrich_event_lifecycle_columns",
    "filter_implemented_etf_dividends",
    "known_unlock_ratio_exceeds_one",
    "latest_unlock_disclosures",
    "sessionize_repurchase_events",
    "unlinked_repurchase",
    "unlock_event_key",
    "unlock_total",
    "unresolved_repurchase",
]

OPEN_ENDED_EVENT_SENTINEL: Final[date] = date(9999, 12, 31)

# Nullable, query-only. A withheld ratio cannot distinguish a valid amount
# from a known conflict. Null means use the ordinary raw disclosure checks.
UNLOCK_DAY_DISPUTED: Final = "_unlock_day_disputed"

_REPURCHASE_PLAN_STAGES: Final[frozenset[str]] = frozenset(
    {"预案", "董事会预案", "股东大会通过"}
)
_REPURCHASE_NEW_PLAN_STAGES: Final[frozenset[str]] = frozenset({"预案", "董事会预案"})
_REPURCHASE_ACTUAL_STAGES: Final[frozenset[str]] = frozenset({"实施", "完成", "实施中"})
_REPURCHASE_COMPLETED_STAGES: Final[frozenset[str]] = frozenset(
    {"完成", "实施完毕", "已完成", "实施完成"}
)
_REPURCHASE_CANCELLED_KEYWORDS: Final[tuple[str, ...]] = (
    "停止实施",
    "股东大会未通过",
    "取消",
    "终止",
    "未通过",
    "作废",
)
_NULL_EXP_ROUND_GAP_DAYS: Final[int] = 180
_ETF_DIV_DEDUP_KEYS: Final[tuple[str, ...]] = ("instrument_id", "ann_date", "ex_date")


def active_event_versions(frame: pl.DataFrame, *, as_of: date) -> pl.DataFrame:
    """Select active versions from events already visible at the caller's clock."""
    # PIT invariant: restrict to currently active (non-superseded) versions at
    # clock BEFORE dropping cancelled rows so a T1 row cancelled/revised at T2
    # never resurrects.
    if "superseded_date" in frame.columns:
        frame = frame.filter(
            pl.col("superseded_date").is_null() | (pl.col("superseded_date") > as_of)
        )
    if "is_cancelled" in frame.columns:
        frame = frame.filter(~pl.col("is_cancelled").fill_null(False))
    return frame


def active_unlock_versions(frame: pl.DataFrame, *, as_of: date) -> pl.DataFrame:
    """Resolve disclosures already visible at the clock, including weekend revisions."""
    return active_event_versions(latest_unlock_disclosures(frame), as_of=as_of)


def latest_unlock_disclosures(frame: pl.DataFrame) -> pl.DataFrame:
    """Keep the last announcement per open, retaining cancellations for alignment."""
    # Two announcement days can have the same next open. In that case the
    # supersession interval alone cannot distinguish them. Select the latest
    # announcement before removing cancellations so an old row never reappears.
    batch = ["event_key", "share_type", "available_date"]
    if {"ann_date", *batch}.issubset(frame.columns):
        frame = frame.filter(pl.col("ann_date") == pl.col("ann_date").max().over(batch))
    return frame


def unlock_event_key() -> pl.Expr:
    """A revision replaces only the same holder and type on this unlock day."""
    return pl.concat_str(
        pl.col("instrument_id").cast(pl.String),
        pl.col("unlock_date").cast(pl.String),
        pl.col("share_type").fill_null(""),
        pl.col("holder_name").fill_null(""),
        separator=":",
    )


def _unlock_values(column: str) -> pl.Expr:
    raw = pl.col(column).cast(pl.Float64)
    values = pl.when(raw.is_finite()).then(raw)
    # Source ratios have up to eight observed decimal places. Keep extra digits
    # through split rows, batches and days, independent of parallel sum order.
    return values.cast(pl.Decimal(38, 16)) if column == "unlock_share_ratio" else values


def known_unlock_ratio_exceeds_one() -> pl.Expr:
    """Missing values cannot undo an excess already established by positive ratios."""
    ratios = _unlock_values("unlock_share_ratio")
    return ratios.filter(ratios > 0).sum() > 1


def unlock_total(column: str) -> pl.Expr:
    """Never publish a partial sum. Sum ratios in decimal before the 5% test."""
    amounts = _unlock_values(column)
    return (
        pl.when(amounts.is_not_null().all())
        .then(amounts.sum())
        .cast(pl.Float64)
        .alias(column)
    )


def _ambiguous_unlock_lots(columns: set[str]) -> pl.Expr:
    """
    Flag possible reuse of a lot within one active security-day.

    Equal lots in a single tranche can belong to different holders. Across
    announcements the holder may have been renamed. Across types the same
    holder may be duplicated. Neither is authority to delete a row.
    """
    if "unlock_shares" not in columns:
        return pl.lit(False)
    day = ["instrument_id", "unlock_date"]
    lot = [*day, "unlock_shares"]
    incomplete = pl.lit(False)
    repeated = pl.lit(False)
    if "ann_date" in columns:
        repeated = pl.col("ann_date").n_unique().over(lot) > 1
        if "unlock_share_ratio" in columns:
            # A merged key can hide a known partial contribution. Other
            # announcements must not inherit clearance from that missing value.
            incomplete = pl.col("unlock_share_ratio").is_null() & (
                pl.col("ann_date").n_unique().over(day) > 1
            )
    if {"holder_name", "share_type"} <= columns:
        # Different amounts, ratios or announcement days cannot establish
        # separate lots. The source key has no independent tranche identifier.
        positive = pl.col("unlock_shares") > 0
        if "unlock_share_ratio" in columns:
            positive |= pl.col("unlock_share_ratio") > 0
        # Some releases repeat a lot with only the width of parentheses
        # changed. Use that collision as a warning, never as a merge key.
        holder = pl.col("holder_name").cast(pl.String)
        spelling = holder.str.replace_all("\uff08", "(", literal=True).str.replace_all(
            "\uff09", ")", literal=True
        )
        repeated |= holder.n_unique().over(*lot, spelling) > 1
        incomplete |= (
            pl.col("share_type").filter(positive).n_unique().over(*day, spelling) > 1
        )
    return incomplete | ((pl.col("unlock_shares") > 0) & repeated)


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
            unlock_total("unlock_shares")
            if "unlock_shares" in cols
            else pl.lit(None, dtype=pl.Float64).alias("unlock_shares")
        ),
        (
            unlock_total("unlock_share_ratio")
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
    over_limit = (
        known_unlock_ratio_exceeds_one()
        if "unlock_share_ratio" in cols
        else pl.lit(False)
    )
    # Only inspect versions visible and active at the decision clock. Retain
    # the original batches for drill-down, but never value a disputed total.
    overlap = _ambiguous_unlock_lots(cols)
    if UNLOCK_DAY_DISPUTED in cols:
        overlap = pl.coalesce(UNLOCK_DAY_DISPUTED, overlap)
    daily = (
        frame.with_columns(overlap.alias("_overlap"))
        .sort(sort_cols, maintain_order=True)
        .group_by(["instrument_id", "unlock_date"], maintain_order=True)
        .agg(*aggs, pl.col("_overlap").any(), over_limit.alias("_over_limit"))
    )
    disputed = pl.col("_overlap") | pl.col("_over_limit")
    return daily.with_columns(
        pl.when(~disputed).then(pl.col(field)).alias(field)
        for field in ("unlock_shares", "unlock_share_ratio")
    ).select(
        "instrument_id",
        "ticker",
        "ann_date",
        "unlock_date",
        "unlock_shares",
        "unlock_share_ratio",
        "holder_name",
        "share_type",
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
    plans = ["instrument_id"]
    if "event_key" in rows.columns:
        plans.append("event_key")
    ordered = rows.sort(
        [*plans, "_progress_date", "ann_date"],
        nulls_last=True,
    )
    round_ids: list[int] = []
    cur_round = 0
    prev_inst: int | None = None
    prev_plan: str | None = None
    prev_date: date | None = None
    prev_done = False

    for row in ordered.select(*plans, "_progress_date", "ann_date", "stage").iter_rows(
        named=True
    ):
        inst = int(row["instrument_id"])
        prog = (
            row["_progress_date"] if isinstance(row["_progress_date"], date) else None
        )
        ann = row["ann_date"] if isinstance(row["ann_date"], date) else None
        eff_date = prog or ann
        stage_str = str(row["stage"] or "").strip()

        is_new_round = (
            prev_inst != inst
            or prev_plan != row.get("event_key")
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
        prev_plan = row.get("event_key")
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


_UNLINKED_REPURCHASE: Final = ":repurchase:unlinked:"


def unlinked_repurchase() -> pl.Expr:
    """Identify disclosures without an attributable plan on the stored key."""
    return (
        pl.col("event_key")
        .cast(pl.String)
        .str.contains(_UNLINKED_REPURCHASE, literal=True)
        .fill_null(False)
    )


def unresolved_repurchase() -> pl.Expr:
    """Same-day cumulative reports can compete even when one says completed."""
    stage = pl.col("stage").cast(pl.String).str.strip_chars()
    # The stage describes progress, not the order of publication. Preserve
    # both identities before a terminal row can split a round by input order.
    comparable_stage = (
        pl.when(stage.is_in(list(_REPURCHASE_ACTUAL_STAGES)))
        .then(pl.lit("实施"))
        .otherwise(stage)
    )
    return (
        unlinked_repurchase()
        | pl.struct(
            "instrument_id", "event_key", "ann_date", comparable_stage.alias("stage")
        ).is_duplicated()
    )


def classify_and_dedup_repurchases(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Distinguish buyback plans from actual execution & deduplicate cumulative rows.

    Per ``local-214`` D3:
    - Tags ``repurchase_stage`` as ``"plan"`` (``预案/董事会预案/股东大会通过``),
      ``"actual"`` (``实施/完成/实施中``), or ``"other"``.
    - Keep distinct plan keys separate for both expiry paths.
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
    # Never collapse different plans into one cumulative progress report.
    dedup = pl.col("repurchase_stage") == "actual"
    if "event_key" in tagged.columns:
        # Check before cumulative deduplication can discard a competing cutoff.
        tagged = tagged.unique(maintain_order=True)
        dedup &= ~unresolved_repurchase()
    actual_rows = tagged.filter(dedup)
    non_actual_rows = tagged.filter(~dedup)
    if actual_rows.is_empty():
        return non_actual_rows

    actual_with_prog = actual_rows.with_columns(
        pl.coalesce("cutoff_date", "ann_date").alias("_progress_date")
    )
    dated_actual = actual_with_prog.filter(pl.col("expiration_date").is_not_null())
    null_exp_actual = actual_with_prog.filter(pl.col("expiration_date").is_null())

    dedup_parts: list[pl.DataFrame] = []
    if not dated_actual.is_empty():
        plan_expiry = ["instrument_id", "expiration_date"]
        if "event_key" in dated_actual.columns:
            plan_expiry.append("event_key")
        dedup_parts.append(
            dated_actual.sort(
                ["instrument_id", "expiration_date", "_progress_date", "ann_date"],
                descending=[False, False, True, True],
                nulls_last=True,
            ).unique(
                subset=plan_expiry,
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


def _is_repurchase_cancelled(stage: str) -> bool:
    return any(kw in stage for kw in _REPURCHASE_CANCELLED_KEYWORDS)


def _is_repurchase_completed(stage: str) -> bool:
    return stage in _REPURCHASE_COMPLETED_STAGES or "实施完毕" in stage


def _repurchase_stage_rank(stage: str) -> int:
    if _is_repurchase_cancelled(stage):
        return 4
    if _is_repurchase_completed(stage):
        return 3
    if stage in _REPURCHASE_ACTUAL_STAGES or "实施" in stage:
        return 2
    if stage in _REPURCHASE_PLAN_STAGES or "预案" in stage or "通过" in stage:
        return 1
    return 0


def _should_open_new_repurchase_session(
    *,
    prev_terminal: bool,
    seen_execution: bool,
    is_new_plan_stage: bool,
    prev_exp: date | None,
    exp_val: date | None,
    prev_day: date | None,
    day_val: date | None,
) -> bool:
    if prev_terminal or (is_new_plan_stage and seen_execution):
        return True
    has_long_gap = (
        prev_day is not None
        and day_val is not None
        and (day_val - prev_day).days > _NULL_EXP_ROUND_GAP_DAYS
    )
    if prev_exp is None or exp_val is None:
        return has_long_gap
    if exp_val == prev_exp:
        return False
    return is_new_plan_stage or has_long_gap


def _order_same_day_repurchase_rows(
    bucket: list[dict[str, object]],
    *,
    session_open: bool,
) -> list[dict[str, object]]:
    """Order same-day rows so closing an open plan precedes opening the next plan."""
    if len(bucket) <= 1 or not session_open:
        return bucket
    has_terminal = any(
        _is_repurchase_completed(str(r.get("stage") or "").strip())
        or _is_repurchase_cancelled(str(r.get("stage") or "").strip())
        for r in bucket
    )
    has_new_plan = any(
        str(r.get("stage") or "").strip() in _REPURCHASE_NEW_PLAN_STAGES for r in bucket
    )
    if not (has_terminal and has_new_plan):
        return bucket

    def _close_first_key(row: dict[str, object]) -> int:
        stage_s = str(row.get("stage") or "").strip()
        is_term = _is_repurchase_completed(stage_s) or _is_repurchase_cancelled(stage_s)
        if is_term:
            return 0
        if stage_s in _REPURCHASE_NEW_PLAN_STAGES:
            return 2
        return 1

    # Python's stable sort preserves the canonical order within each group.
    return sorted(bucket, key=_close_first_key)


def _order_repurchase_rows_for_sessionizing(
    frame: pl.DataFrame,
    time_col: str,
) -> pl.DataFrame:
    cols = set(frame.columns)
    indexed = frame.with_row_index("_orig_row_id")
    stage_expr = (
        pl.col("stage").cast(pl.String).fill_null("").str.strip_chars()
        if "stage" in cols
        else pl.lit("", dtype=pl.String)
    )
    sort_cols: list[str] = ["instrument_id", time_col]
    if "ann_date" in cols and time_col != "ann_date":
        sort_cols.append("ann_date")
    if "cutoff_date" in cols:
        sort_cols.append("cutoff_date")
    # Resolve ties by remaining primary-key fields. Physical order can change
    # on each merge, even for instruments outside the incoming date window.
    sort_cols.append("_stage_rank")
    sort_cols.extend(c for c in ("stage", "expiration_date") if c in cols)
    stage_list = indexed.select(stage_expr.alias("_stage"))["_stage"].to_list()
    ranks = [_repurchase_stage_rank(str(s)) for s in stage_list]
    return indexed.with_columns(pl.Series("_stage_rank", ranks, dtype=pl.Int64)).sort(
        sort_cols, nulls_last=True
    )


def _group_repurchase_day_buckets(
    ordered: pl.DataFrame,
    *,
    time_col: str,
    select_cols: list[str],
) -> list[tuple[int, list[dict[str, object]]]]:
    buckets: list[tuple[int, list[dict[str, object]]]] = []
    cur_key: tuple[int, date | None] | None = None
    cur_rows: list[dict[str, object]] = []
    for row in ordered.select(select_cols).iter_rows(named=True):
        inst = int(row["instrument_id"])
        day_raw = row.get(time_col) or row.get("ann_date")
        day_val = day_raw if isinstance(day_raw, date) else None
        key = (inst, day_val)
        if cur_key is None or key == cur_key:
            cur_key = key
            cur_rows.append(row)
        else:
            buckets.append((cur_key[0], cur_rows))
            cur_key = key
            cur_rows = [row]
    if cur_key is not None and cur_rows:
        buckets.append((cur_key[0], cur_rows))
    return buckets


def sessionize_repurchase_events(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Partition per-instrument ``corp_repurchase_events`` into buyback plan sessions.

    Upstream repurchase feeds carry no ``plan_id``. Walking each instrument's
    announcements chronologically assigns deterministic
    ``event_key = "{instrument_id}:repurchase:{plan_seq}"`` and ``is_cancelled``:

    - Parallel proposals with competing expiries retain their announcement
      identity. Until a standalone dated proposal, each disclosure retains
      its own key so an unassigned update cannot supersede a different plan.
    - Terminal completed stages (``完成`` / ``实施完毕``) close the current
      ``plan_seq`` so the next announcement starts ``plan_seq + 1``.
    - Terminal cancelled stages (``停止实施`` / ``股东大会未通过`` / ``取消`` /
      ``终止``) mark ``is_cancelled = True`` and close the current ``plan_seq``.
    - A fresh ``预案`` / ``董事会预案`` arriving after execution has already begun
      (or after a >180d gap with a changed or null ``expiration_date``) opens a new
      ``plan_seq`` so missing terminal rows never merge distinct buyback rounds.
    """
    if frame.is_empty():
        out = frame
        if "event_key" not in out.columns:
            out = out.with_columns(pl.Series("event_key", [], dtype=pl.String))
        if "is_cancelled" not in out.columns:
            out = out.with_columns(pl.Series("is_cancelled", [], dtype=pl.Boolean))
        return out

    cols = set(frame.columns)
    time_col = "available_date" if "available_date" in cols else "ann_date"
    ordered = _order_repurchase_rows_for_sessionizing(frame, time_col)
    select_cols = list(
        dict.fromkeys(
            [
                "_orig_row_id",
                "instrument_id",
                time_col,
                *(
                    c
                    for c in ("ann_date", "stage", "cutoff_date", "expiration_date")
                    if c in cols
                ),
            ]
        )
    )
    event_keys_by_orig: dict[int, str] = {}
    cancelled_by_orig: dict[int, bool] = {}

    prev_inst: int | None = None
    plan_seq = 0
    unlinked = False
    prev_terminal = False
    seen_execution = False
    prev_exp: date | None = None
    prev_day: date | None = None

    for inst, bucket in _group_repurchase_day_buckets(
        ordered, time_col=time_col, select_cols=select_cols
    ):
        # A missing expiry alongside a dated proposal is also ambiguous.
        proposal_expiries = {
            row.get("expiration_date")
            for row in bucket
            if str(row.get("stage") or "").strip() in _REPURCHASE_NEW_PLAN_STAGES
        }
        session_open = prev_inst == inst and not prev_terminal
        for row in _order_same_day_repurchase_rows(bucket, session_open=session_open):
            raw_orig = row["_orig_row_id"]
            orig_id = raw_orig if isinstance(raw_orig, int) else 0
            stage_str = str(row.get("stage") or "").strip()
            day_raw = row.get(time_col) or row.get("ann_date")
            day_val = day_raw if isinstance(day_raw, date) else None
            exp_raw = row.get("expiration_date")
            exp_val = exp_raw if isinstance(exp_raw, date) else None

            is_cancelled = _is_repurchase_cancelled(stage_str)
            is_completed = _is_repurchase_completed(stage_str)
            is_new_plan = stage_str in _REPURCHASE_NEW_PLAN_STAGES
            is_exec = stage_str in _REPURCHASE_ACTUAL_STAGES or "实施" in stage_str

            if prev_inst != inst:
                unlinked = False
                plan_seq, prev_terminal, seen_execution = 1, False, False
                prev_exp, prev_day = None, None
            elif _should_open_new_repurchase_session(
                prev_terminal=prev_terminal,
                seen_execution=seen_execution,
                is_new_plan_stage=is_new_plan,
                prev_exp=prev_exp,
                exp_val=exp_val,
                prev_day=prev_day,
                day_val=day_val,
            ):
                plan_seq += 1
                prev_terminal, seen_execution, prev_exp = False, False, None

            if is_new_plan:
                unlinked = len(proposal_expiries) > 1 or (unlinked and exp_val is None)
            if unlinked:
                # A stable sort cannot identify which proposal a later report updates.
                # Isolate each disclosure without renumbering other rounds.
                event_keys_by_orig[orig_id] = (
                    f"{inst}{_UNLINKED_REPURCHASE}{row.get('ann_date')}:"
                    f"{stage_str}:{row.get('cutoff_date')}:{exp_val}"
                )
            else:
                event_keys_by_orig[orig_id] = f"{inst}:repurchase:{plan_seq}"
            cancelled_by_orig[orig_id] = is_cancelled

            prev_inst = inst
            prev_day = day_val if day_val is not None else prev_day
            prev_exp = exp_val if exp_val is not None else prev_exp
            seen_execution = seen_execution or (is_exec and not is_cancelled)
            prev_terminal = is_completed or is_cancelled

    n = frame.height
    return frame.with_columns(
        pl.Series(
            "event_key", [event_keys_by_orig[i] for i in range(n)], dtype=pl.String
        ),
        pl.Series(
            "is_cancelled", [cancelled_by_orig[i] for i in range(n)], dtype=pl.Boolean
        ),
    )


def _next_trading_day_strict(
    day: date,
    reference_store: ReferenceReaderPort | None,
    *,
    exchange: str,
) -> date:
    return next_trading_day_with_fallback(day, reference_store, exchange=exchange)


def _default_event_key_expr(dataset_key: str, cols: set[str]) -> pl.Expr:
    iid = pl.col("instrument_id").cast(pl.String)
    if dataset_key == "fin_earnings_events":
        return pl.concat_str(
            [
                iid,
                pl.col("event_type").cast(pl.String).fill_null(""),
                pl.col("period_end_date").cast(pl.String).fill_null(""),
            ],
            separator=":",
        )
    if dataset_key in {"corp_dividend_events", "etf_dividend_events"}:
        period_cols = [
            c for c in ("period_end_date", "base_date", "ex_date") if c in cols
        ]
        anchor = (
            pl.coalesce(period_cols).cast(pl.String).fill_null("")
            if period_cols
            else pl.lit("")
        )
        return pl.concat_str([iid, anchor], separator=":")
    if dataset_key == "corp_holder_count_events":
        return pl.concat_str(
            [iid, pl.col("record_date").cast(pl.String).fill_null("")],
            separator=":",
        )
    if dataset_key == "corp_share_unlock_events":
        return unlock_event_key()
    if dataset_key == "corp_insider_trade_events":
        begin_expr = (
            pl.col("begin_date").cast(pl.String).fill_null("")
            if "begin_date" in cols
            else pl.lit("", dtype=pl.String)
        )
        return pl.concat_str(
            [
                iid,
                pl.col("holder_name").cast(pl.String).fill_null(""),
                pl.col("trade_direction").cast(pl.String).fill_null(""),
                begin_expr,
                pl.col("close_date").cast(pl.String).fill_null(""),
            ],
            separator=":",
        )
    return iid


def _ensure_event_stage_column(dataset_key: str, out: pl.DataFrame) -> pl.DataFrame:
    if dataset_key == "fin_earnings_events":
        stage_fallback = (
            pl.col("event_type").cast(pl.String).str.strip_chars().replace("", None)
            if "event_type" in out.columns
            else pl.lit(None, dtype=pl.String)
        )
        candidates: list[pl.Expr] = []
        if "event_stage" in out.columns:
            candidates.append(
                pl.col("event_stage")
                .cast(pl.String)
                .str.strip_chars()
                .replace("", None)
            )
        candidates.extend([stage_fallback, pl.lit("unknown", dtype=pl.String)])
        return out.with_columns(pl.coalesce(candidates).alias("event_stage"))
    if dataset_key == "corp_insider_trade_events":
        had_trade_stage = "trade_stage" in out.columns
        classified = classify_holder_trade_stage(out)
        candidates = []
        if "event_stage" in out.columns:
            candidates.append(
                pl.col("event_stage")
                .cast(pl.String)
                .str.strip_chars()
                .replace("", None)
            )
        candidates.extend(
            [
                pl.col("trade_stage").cast(pl.String),
                pl.lit("actual", dtype=pl.String),
            ]
        )
        enriched = classified.with_columns(pl.coalesce(candidates).alias("event_stage"))
        return enriched if had_trade_stage else enriched.drop("trade_stage")
    return out


def enrich_event_lifecycle_columns(
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    exchange: str = "SSE",
) -> pl.DataFrame:
    """
    Populate canonical ``_events`` lifecycle columns for Tier 1 Parquet storage.

    Guarantees non-null ``available_date`` (``strict > know_date``), deterministic
    ``event_key``, ``is_cancelled``, and ``superseded_date`` (open-ended
    ``date(9999, 12, 31)``).
    """
    if frame.is_empty():
        out = frame
        defaults: list[tuple[str, pl.DataType | type[pl.DataType]]] = [
            ("available_date", pl.Date),
            ("event_key", pl.String),
            ("is_cancelled", pl.Boolean),
            ("superseded_date", pl.Date),
        ]
        if dataset_key in {"fin_earnings_events", "corp_insider_trade_events"}:
            defaults.append(("event_stage", pl.String))
        missing = [
            pl.Series(name, [], dtype=dtype)
            for name, dtype in defaults
            if name not in out.columns
        ]
        return out.with_columns(missing) if missing else out

    out = frame
    if (
        "available_date" not in out.columns
        or out.get_column("available_date").null_count() > 0
    ):
        know_expr = (
            pl.coalesce(["imp_ann_date", "ann_date"])
            if dataset_key == "corp_dividend_events" and "imp_ann_date" in out.columns
            else pl.col("ann_date")
        )
        know_series = out.select(know_expr.cast(pl.Date).alias("_k"))["_k"]
        uniq = [
            d
            for d in know_series.drop_nulls().unique().to_list()
            if isinstance(d, date)
        ]
        dmap = {
            d: _next_trading_day_strict(d, reference_store, exchange=exchange)
            for d in uniq
        }
        existing_avail = (
            out.get_column("available_date").to_list()
            if "available_date" in out.columns
            else [None] * out.height
        )
        computed_avail = [
            ex
            if isinstance(ex, date)
            else (dmap.get(k) if isinstance(k, date) else None)
            for ex, k in zip(existing_avail, know_series.to_list(), strict=True)
        ]
        out = out.with_columns(
            pl.Series("available_date", computed_avail, dtype=pl.Date)
        )

    if dataset_key == "corp_repurchase_events":
        out = sessionize_repurchase_events(out)
    else:
        if (
            "event_key" not in out.columns
            or out.get_column("event_key").null_count() > 0
        ):
            key_expr = _default_event_key_expr(dataset_key, set(out.columns))
            if "event_key" in out.columns:
                key_expr = pl.coalesce([pl.col("event_key"), key_expr])
            out = out.with_columns(key_expr.alias("event_key"))
        if (
            "is_cancelled" not in out.columns
            or out.get_column("is_cancelled").null_count() > 0
        ):
            out = out.with_columns(
                pl.col("is_cancelled")
                .cast(pl.Boolean)
                .fill_null(False)
                .alias("is_cancelled")
                if "is_cancelled" in out.columns
                else pl.lit(False, dtype=pl.Boolean).alias("is_cancelled")
            )

    out = _ensure_event_stage_column(dataset_key, out)

    # Keep the payload in place. A full hash join on long event keys costs
    # several GiB on the unlock partition. Only sort the two lifecycle columns.
    key = pl.col("event_key")
    visible = pl.col("available_date")
    ends = (
        out.select("event_key", "available_date")
        .with_row_index()
        .sort("event_key", "available_date")
        .select(
            "index",
            # Equal dates share one successor. Every key ends with a sentinel,
            # so backward fill cannot cross keys, even on the last open.
            pl.when(key.is_null() | visible.is_null() | key.ne_missing(key.shift(-1)))
            .then(OPEN_ENDED_EVENT_SENTINEL)
            .when(visible != visible.shift(-1))
            .then(visible.shift(-1))
            .backward_fill()
            .cast(pl.Date)
            .alias("superseded_date"),
        )
        .sort("index")
    )
    out = out.drop("superseded_date", strict=False)
    return out.with_columns(ends["superseded_date"])
