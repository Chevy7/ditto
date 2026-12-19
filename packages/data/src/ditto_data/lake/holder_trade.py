"""
Canonical stage classification and risk-window filtering for ``smart_holder_trade``.

Single authoritative implementation shared by ``CapitalStore``, factor panel
minefield masks, instrument risk profile, today summary, and market calendar
per ``local-213`` D1.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Final, Literal

import polars as pl

__all__ = [
    "REDUCTION_DIRECTION_TOKENS",
    "HolderTradeStage",
    "classify_holder_trade_stage",
    "filter_active_reduction_risk",
]

type HolderTradeStage = Literal["plan", "plan_summary", "actual"]

REDUCTION_DIRECTION_TOKENS: Final[frozenset[str]] = frozenset(
    {"DE", "SELL", "减", "减持"}
)

_PLAN_STAGE_KEYWORDS: Final[tuple[str, ...]] = ("预案", "计划")


def _is_plan_stage_text(cur_stage: object) -> bool:
    if not isinstance(cur_stage, str):
        return False
    return any(kw in cur_stage for kw in _PLAN_STAGE_KEYWORDS)


def _is_reduction_token(in_de: object) -> bool:
    if not isinstance(in_de, str):
        return False
    token = in_de.strip().upper()
    if token in {"DE", "SELL"}:
        return True
    return "减" in in_de


_MIN_SUMMARY_SIBLINGS = 2


def _col_or_nones(frame: pl.DataFrame, cols: set[str], name: str, n: int) -> list[Any]:
    return frame.get_column(name).to_list() if name in cols else [None] * n


def _is_plan_summary_candidate(
    idx: int,
    idxs: list[int],
    begin_col: list[Any],
    close_col: list[Any],
    after_col: list[Any],
) -> bool:
    b_sum = begin_col[idx]
    c_sum = close_col[idx]
    if not (isinstance(b_sum, date) and isinstance(c_sum, date)) or b_sum > c_sum:
        return False
    covered_children: list[int] = []
    for other in idxs:
        if other == idx:
            continue
        c_child = close_col[other]
        if not isinstance(c_child, date):
            continue
        b_raw = begin_col[other]
        b_child = b_raw if isinstance(b_raw, date) else c_child
        if (
            b_sum <= b_child
            and c_child <= c_sum
            and (b_sum < b_child or c_child < c_sum)
        ):
            covered_children.append(other)
    if len(covered_children) < _MIN_SUMMARY_SIBLINGS:
        return False
    after_sum = after_col[idx]
    if after_sum is None:
        return True
    child_has_pos = any(
        (val := after_col[c]) is not None and float(val) > 0.0 for c in covered_children
    )
    return float(after_sum) == 0.0 and child_has_pos


def classify_holder_trade_stage(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Classify ``smart_holder_trade`` rows into ``plan`` / ``plan_summary`` / ``actual``.

    Strict 4-tier priority table (``local-213`` D1):
    1. ``cur_stage`` non-null and contains ``"预案"`` or ``"计划"`` -> ``"plan"``
    2. ``close_date > ann_date`` -> ``"plan"``
    3. Within the same ``(instrument_id, ann_date, holder_name, in_de)`` group of >= 2
       rows, a non-plan row whose ``[begin_date, close_date]`` covers >= 2 sibling
       detail intervals (at least strictly narrower than the summary interval) AND
       (``after_share IS NULL`` or (``after_share == 0`` and sibling details contain
       ``after_share > 0``)) -> ``"plan_summary"``
    4. All remaining rows -> ``"actual"``
    """
    if frame.is_empty():
        if "trade_stage" in frame.columns:
            return frame.with_columns(pl.col("trade_stage").cast(pl.String))
        return frame.with_columns(pl.lit(None, dtype=pl.String).alias("trade_stage"))

    n = frame.height
    cols = set(frame.columns)
    inst_col = _col_or_nones(frame, cols, "instrument_id", n)
    ann_col = _col_or_nones(frame, cols, "ann_date", n)
    holder_col = _col_or_nones(frame, cols, "holder_name", n)
    in_de_col = _col_or_nones(frame, cols, "in_de", n)
    begin_col = _col_or_nones(frame, cols, "begin_date", n)
    close_col = _col_or_nones(frame, cols, "close_date", n)
    after_col = _col_or_nones(frame, cols, "after_share", n)
    cur_stage_col = _col_or_nones(frame, cols, "cur_stage", n)

    stages: list[HolderTradeStage] = ["actual"] * n
    groups: dict[tuple[object, object, object, object], list[int]] = {}

    for i in range(n):
        ann_d = ann_col[i]
        close_d = close_col[i]
        if _is_plan_stage_text(cur_stage_col[i]) or (
            isinstance(close_d, date) and isinstance(ann_d, date) and close_d > ann_d
        ):
            stages[i] = "plan"
            continue
        key = (inst_col[i], ann_d, holder_col[i], in_de_col[i])
        groups.setdefault(key, []).append(i)

    for idxs in groups.values():
        if len(idxs) < _MIN_SUMMARY_SIBLINGS:
            continue
        for idx in idxs:
            if _is_plan_summary_candidate(idx, idxs, begin_col, close_col, after_col):
                stages[idx] = "plan_summary"

    return frame.with_columns(pl.Series("trade_stage", stages, dtype=pl.String))


def filter_active_reduction_risk(
    frame: pl.DataFrame,
    *,
    as_of_date: date,
    lookback_days: int = 30,
) -> pl.DataFrame:
    """
    Filter PIT-visible ``smart_holder_trade`` rows for active reduction minefield risk.

    Assumes caller has already truncated ``frame`` to PIT-visible records at
    ``QueryClock`` (``PRE_OPEN(next_trading_day(ann_date)) <= clock``).

    Matches ``in_de`` reduction rows where either:
    - ``trade_stage == "plan"`` and ``as_of_date <= close_date`` and
      ``(begin_date IS NULL or begin_date <= as_of_date + lookback_days)``
    - ``trade_stage == "actual"`` and ``close_date >= as_of_date - lookback_days``
      (falling back to ``ann_date`` if ``close_date`` is missing on legacy rows)

    ``"plan_summary"`` rows are excluded to prevent double counting or blocking
    expired plans.
    """
    classified = (
        frame if "trade_stage" in frame.columns else classify_holder_trade_stage(frame)
    )
    if classified.is_empty():
        return classified

    in_de_upper = pl.col("in_de").cast(pl.String).str.strip_chars().str.to_uppercase()
    is_reduction = in_de_upper.is_in(["DE", "SELL"]) | pl.col("in_de").cast(
        pl.String
    ).str.contains("减")

    future_bound = as_of_date + timedelta(days=lookback_days)
    past_bound = as_of_date - timedelta(days=lookback_days)

    has_begin = "begin_date" in classified.columns
    has_close = "close_date" in classified.columns

    begin_expr = (
        pl.col("begin_date").cast(pl.Date) if has_begin else pl.lit(None, dtype=pl.Date)
    )
    close_expr = (
        pl.col("close_date").cast(pl.Date) if has_close else pl.lit(None, dtype=pl.Date)
    )
    ann_expr = pl.col("ann_date").cast(pl.Date)
    effective_actual_date = pl.coalesce([close_expr, ann_expr])

    plan_active = (
        (pl.col("trade_stage") == "plan")
        & close_expr.is_not_null()
        & (close_expr >= pl.lit(as_of_date))
        & (begin_expr.is_null() | (begin_expr <= pl.lit(future_bound)))
    )
    actual_active = (
        (pl.col("trade_stage") == "actual")
        & effective_actual_date.is_not_null()
        & (effective_actual_date >= pl.lit(past_bound))
    )

    return classified.filter(
        is_reduction.fill_null(False) & (plan_active | actual_active).fill_null(False)
    )
