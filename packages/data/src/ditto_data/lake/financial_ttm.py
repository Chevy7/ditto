"""
A-share strictly causal PIT single-quarter & rolling TTM financial builder.

Closes ``local-162`` (late partial NULL receipt erasing prior non-null values)
and ``local-152`` (double-lag financial availability) while providing precomputed
quarterly YoY and 8-quarter PIT statistics for fundamental/growth/quality factors.

Key invariants:
1. Field-level non-null coalescing deduplication by disclosure key
   ``(instrument_id, end_date, effective_ann_date)`` prioritizing
   ``(report_type == 1, update_flag == 1, latest receipt order)`` and preserving
   prior non-null numeric fields when a later receipt arrives with NULLs.
   Erased-field backfill warnings are recorded into ``dq_anomalies``.
2. Strictly causal single-quarter flow decomposition
   ``Q(q) = YTD(q) - YTD(q-1)`` and rolling TTM
   ``TTM(q) = YTD(q) + FY_prev - YTD_prev_same_q`` referencing ONLY disclosures
   of the same ``instrument_id`` with ``effective_ann_date <= A``.
3. Single business-time anchor ``available_date`` mapped via the trading
   calendar using ``first_trading_day_strictly_after(effective_ann_date)``
   (strictly ``> effective_ann_date``, effective at ``PRE_OPEN(available_date)``
   so evening trading-day disclosures never leak into same-day ``POST_CLOSE``
   features and Friday/Saturday announcements collapse cleanly to Monday).
   Output sorted by ``(instrument_id, available_date, period_end_date)``.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.schemas import (
    empty_lake_frame,
    get_lake_schema,
    validate_and_align_frame,
)

__all__ = [
    "FINA_INDICATOR_CORE_COLUMNS",
    "FinancialDedupResult",
    "FinancialTTMBuildResult",
    "build_financial_ttm",
    "deduplicate_financial_disclosures",
]

# High-value fina_indicator_vip columns merged causally into financial_ttm.
# Note: upstream ``q_dtprofit_yoy`` is 100% NULL in Tushare; single-quarter
# deducted net profit YoY is derived causally from ``q_dtprofit`` (RMB yuan).
FINA_INDICATOR_CORE_COLUMNS: Final[tuple[str, ...]] = (
    "profit_dedt",
    "q_dtprofit",
    "fcff",
    "q_roe",
    "dt_netprofit_yoy",
    "q_netprofit_yoy",
    "q_dtprofit_yoy",
    "q_sales_yoy",
    "q_profit_yoy",
    "roe",
    "roe_waa",
    "roa",
    "roic",
    "grossprofit_margin",
    "netprofit_margin",
    "debt_to_assets",
    "current_ratio",
    "eps",
    "bps",
    "ocfps",
)

# Percentage-valued columns in Tushare fina_indicator converted to decimal (/ 100).
_FINA_PCT_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "q_roe",
        "dt_netprofit_yoy",
        "q_netprofit_yoy",
        "q_dtprofit_yoy",
        "q_sales_yoy",
        "q_profit_yoy",
        "roe",
        "roe_waa",
        "roa",
        "roic",
        "grossprofit_margin",
        "netprofit_margin",
        "debt_to_assets",
    }
)

_FLOW_RAW_FIELDS: Final[tuple[str, ...]] = (
    "total_revenue",
    "operating_profit",
    "net_profit_parent",
    "operating_cash_flow",
    "basic_eps",
)

_FLOW_FINA_FIELDS: Final[tuple[str, ...]] = (
    "profit_dedt",
    "fcff",
)

_RAW_NUMERIC_FIELDS: Final[tuple[str, ...]] = (
    "total_revenue",
    "operating_cost",
    "operating_profit",
    "net_profit_parent",
    "basic_eps",
    "rd_expense",
    "total_shares",
    "total_assets",
    "total_liabilities",
    "parent_equity",
    "cash_and_equivalents",
    "total_current_assets",
    "total_current_liabilities",
    "operating_cash_flow",
    "capex",
    "free_cashflow",
)

_QUARTER_MONTHS: Final[tuple[int, int, int, int]] = (3, 6, 9, 12)
_PREV_QUARTER_END: Final[dict[int, tuple[int, int]]] = {
    6: (3, 31),
    9: (6, 30),
    12: (9, 30),
}
_MIN_STABILITY_QUARTERS: Final[int] = 8
_MIN_STD_SAMPLES: Final[int] = 2


@dataclass(frozen=True, slots=True)
class FinancialDedupResult:
    """Result of field-level non-null coalescing disclosure deduplication."""

    frame: pl.DataFrame
    erased_field_count: int
    erased_fields_by_column: dict[str, int]
    dropped_null_date_rows: int


@dataclass(frozen=True, slots=True)
class FinancialTTMBuildResult:
    """Result of strictly causal PIT single-quarter & TTM construction."""

    frame: pl.DataFrame
    erased_field_count: int
    erased_fields_by_column: dict[str, int]
    dropped_null_date_rows: int


def _as_float(val: object) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int | float | Decimal):
        num = float(val)
        return num if math.isfinite(num) else None
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return None
        try:
            num = float(raw)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _as_int(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float) and math.isfinite(val):
        return int(val)
    if isinstance(val, str) and val.strip():
        try:
            return int(val.strip())
        except ValueError:
            return None
    return None


_COMPACT_DATE_LEN: Final[int] = 8
_ISO_DATE_LEN: Final[int] = 10
_Q1_MONTH: Final[int] = 3
_FY_MONTH: Final[int] = 12


def _parse_date(val: object) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    raw = str(val).strip()
    if len(raw) == _COMPACT_DATE_LEN and raw.isdigit():
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    if len(raw) >= _ISO_DATE_LEN:
        try:
            return date.fromisoformat(raw[:_ISO_DATE_LEN])
        except ValueError:
            return None
    return None


_REPORT_TYPE_RANK: Final[dict[int, int]] = {
    1: 4,  # Consolidated statement (highest priority)
    4: 3,  # Adjusted consolidated statement
    5: 2,  # Pre-adjusted consolidated statement
    11: 1,  # Legacy adjusted consolidated statement
}
_CONSOLIDATED_REPORT_TYPES: Final[frozenset[int]] = frozenset(_REPORT_TYPE_RANK)


def _report_type_rank(report_type: int | None) -> int:
    """Rank Tushare report_type: consolidated 1 > adjusted 4 > pre-adj 5 > 11."""
    if report_type is None:
        return 0
    return _REPORT_TYPE_RANK.get(report_type, 0)


def _priority_key(row: dict[str, object], seq: int) -> tuple[int, int, int]:
    """Higher tuple wins: report_type (1 > 4 > 5 > 11) > update_flag > receipt."""
    rt = _as_int(row.get("report_type"))
    uf = _as_int(row.get("update_flag"))
    rt_rank = _report_type_rank(rt)
    uf_rank = 1 if uf == 1 else 0
    return (rt_rank, uf_rank, seq)


def _coalesce_disclosure_group(
    key: tuple[int, date, date, str, int],
    entries: list[tuple[int, dict[str, object]]],
    value_cols: tuple[str, ...],
) -> tuple[dict[str, object], dict[str, int]]:
    ranked = sorted(
        entries,
        key=lambda item: _priority_key(item[1], item[0]),
        reverse=True,
    )
    best_row = dict(ranked[0][1])
    eff_ann = key[2]
    if best_row.get("first_ann_date") is None:
        best_row["first_ann_date"] = eff_ann
    if best_row.get("ann_date") is None:
        best_row["ann_date"] = eff_ann

    erased: dict[str, int] = {}
    for col in value_cols:
        best_val = _as_float(best_row.get(col))
        if best_val is not None:
            best_row[col] = best_val
            continue
        for _, earlier in ranked[1:]:
            earlier_val = _as_float(earlier.get(col))
            if earlier_val is not None:
                best_row[col] = earlier_val
                erased[col] = erased.get(col, 0) + 1
                break
    return best_row, erased


def _effective_disclosure_date(
    f_ann_date: date | None,
    ann_date: date | None,
    update_flag: object,
) -> date | None:
    """
    Resolve PIT business-time disclosure date without restatement look-ahead.

    Original disclosures anchor at ``f_ann_date`` (falling back to ``ann_date``).
    When a restated filing (``update_flag == 1``) carries a later ``ann_date``
    than ``f_ann_date``, anchor at ``ann_date`` so the restatement becomes
    visible on its true revision date rather than overwriting the earlier PIT
    snapshot. Same-day partial updates (``ann_date == f_ann_date``) stay in the
    same key group so ``local-162`` non-null coalescing continues to apply.
    """
    is_update = False
    if isinstance(update_flag, bool):
        is_update = update_flag
    elif isinstance(update_flag, (int, float)):
        is_update = int(update_flag) == 1
    elif isinstance(update_flag, str) and update_flag.strip().isdigit():
        is_update = int(update_flag.strip()) == 1

    if (
        is_update
        and f_ann_date is not None
        and ann_date is not None
        and ann_date > f_ann_date
    ):
        return ann_date
    return f_ann_date or ann_date


def _record_erased_dq(
    catalog_store: LakeCatalogStore | None,
    *,
    dataset_key: str,
    erased_by_col: dict[str, int],
    affected_instruments: set[int],
    latest_erased_date: date | None,
) -> None:
    total_erased = sum(erased_by_col.values())
    if catalog_store is None or total_erased <= 0:
        return
    col_summary = ", ".join(
        f"{col}={cnt}" for col, cnt in sorted(erased_by_col.items())
    )
    catalog_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key=dataset_key,
            trade_date=latest_erased_date,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="FINANCIAL_NULL_ERASE_BACKFILLED",
            reason=(
                f"Backfilled {total_erased} late-NULL erased financial field(s) "
                f"across {len(affected_instruments)} instrument(s): {col_summary}"
            ),
            disposition="open",
        )
    )


def _filter_consolidated_rows(raw_df: pl.DataFrame) -> pl.DataFrame:
    """Drop non-consolidated statements (e.g. parent-company or single-quarter)."""
    if "report_type" not in raw_df.columns:
        return raw_df
    parsed = pl.col("report_type").cast(pl.Int64, strict=False)
    return raw_df.filter(
        parsed.is_null() | parsed.is_in(sorted(_CONSOLIDATED_REPORT_TYPES))
    )


def deduplicate_financial_disclosures(
    raw_df: pl.DataFrame,
    *,
    catalog_store: LakeCatalogStore | None = None,
    dataset_key: str = "fin_statement_vintages",
    include_statement_type: bool = True,
    include_report_type: bool = False,
    numeric_columns: tuple[str, ...] | None = None,
) -> FinancialDedupResult:
    """
    Deduplicate financial disclosures with field-level non-null coalescing.

    Groups rows by ``(instrument_id, end_date, effective_ann_date[, statement_type]
    [, report_type])`` where ``effective_ann_date = coalesce(f_ann_date, ann_date)``.
    Rows missing both announcement dates are dropped fail-closed.

    Within each group, rows are ranked by ``(report_type, update_flag == 1,
    input_order)`` descending (never filtering out ``update_flag == 0``). Every
    numeric column takes the highest-priority non-null value
    (``coalesce(new, previous_non_null)``), preventing a late partial receipt
    from erasing previously reported fields (``local-162``).
    """
    raw_df = _filter_consolidated_rows(raw_df)
    if raw_df.is_empty():
        return FinancialDedupResult(
            frame=raw_df,
            erased_field_count=0,
            erased_fields_by_column={},
            dropped_null_date_rows=0,
        )

    value_cols = (
        tuple(col for col in numeric_columns if col in raw_df.columns)
        if numeric_columns is not None
        else tuple(
            col
            for col in raw_df.columns
            if col in _RAW_NUMERIC_FIELDS or col in FINA_INDICATOR_CORE_COLUMNS
        )
    )
    has_stmt = include_statement_type and "statement_type" in raw_df.columns
    has_rt = include_report_type and "report_type" in raw_df.columns

    groups: dict[
        tuple[int, date, date, str, int], list[tuple[int, dict[str, object]]]
    ] = defaultdict(list)
    dropped_null_dates = 0

    for seq, row in enumerate(raw_df.iter_rows(named=True)):
        eff_ann = _effective_disclosure_date(
            _parse_date(row.get("first_ann_date")),
            _parse_date(row.get("ann_date")),
            row.get("update_flag"),
        )
        end_d = _parse_date(row.get("period_end_date"))
        iid = row.get("instrument_id")
        if eff_ann is None or end_d is None or iid is None:
            dropped_null_dates += 1
            continue
        rt_val = (_as_int(row.get("report_type")) or 1) if has_rt else 0
        key = (
            int(iid),
            end_d,
            eff_ann,
            str(row.get("statement_type") or "") if has_stmt else "",
            rt_val,
        )
        groups[key].append((seq, row))

    merged_rows: list[dict[str, object]] = []
    erased_by_col: dict[str, int] = defaultdict(int)
    affected_instruments: set[int] = set()
    latest_erased_date: date | None = None

    for key in sorted(groups):
        best_row, group_erased = _coalesce_disclosure_group(
            key, groups[key], value_cols
        )
        # Anchor restated disclosures on their effective PIT disclosure date so
        # they never collide with or overwrite the original filing PK.
        if "first_ann_date" in raw_df.columns:
            best_row["first_ann_date"] = key[2]
        if group_erased:
            affected_instruments.add(key[0])
            if latest_erased_date is None or key[2] > latest_erased_date:
                latest_erased_date = key[2]
            for col, cnt in group_erased.items():
                erased_by_col[col] += cnt
        merged_rows.append(best_row)

    total_erased = sum(erased_by_col.values())
    _record_erased_dq(
        catalog_store,
        dataset_key=dataset_key,
        erased_by_col=erased_by_col,
        affected_instruments=affected_instruments,
        latest_erased_date=latest_erased_date,
    )

    if not merged_rows:
        return FinancialDedupResult(
            frame=raw_df.head(0),
            erased_field_count=total_erased,
            erased_fields_by_column=dict(erased_by_col),
            dropped_null_date_rows=dropped_null_dates,
        )

    out = pl.DataFrame(merged_rows, schema=raw_df.schema)
    return FinancialDedupResult(
        frame=out,
        erased_field_count=total_erased,
        erased_fields_by_column=dict(erased_by_col),
        dropped_null_date_rows=dropped_null_dates,
    )


_SATURDAY_WEEKDAY = 5


def _resolve_available_date(
    effective_ann_date: date,
    reference_store: ReferenceReaderPort | None,
    *,
    exchange: str,
) -> date:
    """Map announcement date A to ``first_trading_day_strictly_after(A)`` (PRE_OPEN)."""
    if reference_store is None:
        candidate = effective_ann_date + timedelta(days=1)
        while candidate.weekday() >= _SATURDAY_WEEKDAY:
            candidate += timedelta(days=1)
        return candidate
    return reference_store.first_trading_day_strictly_after(
        effective_ann_date, exchange=exchange
    )


def _prev_quarter_end(end_date: date) -> date | None:
    prev_md = _PREV_QUARTER_END.get(end_date.month)
    if prev_md is None:
        return None
    return date(end_date.year, prev_md[0], prev_md[1])


def _prior_year_same_quarter(end_date: date) -> date:
    return date(end_date.year - 1, end_date.month, end_date.day)


def _prior_fiscal_year_end(end_date: date) -> date:
    return date(end_date.year - 1, 12, 31)


def _yoy_growth(curr: float | None, prev: float | None) -> float | None:
    if curr is None or prev is None or prev == 0.0:
        return None
    return (curr - prev) / abs(prev)


def _sample_std(values: list[float]) -> float | None:
    n = len(values)
    if n < _MIN_STD_SAMPLES:
        return None
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return math.sqrt(var)


def _pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < _MIN_STD_SAMPLES or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    if dx <= 0.0 or dy <= 0.0:
        return None
    return num / math.sqrt(dx * dy)


def _quarter_index(end_date: date) -> int | None:
    if end_date.month not in _QUARTER_MONTHS:
        return None
    return end_date.year * 4 + (end_date.month // 3 - 1)


def _end_date_from_quarter_index(q_idx: int) -> date:
    year, q_zero = divmod(q_idx, 4)
    month_days = ((3, 31), (6, 30), (9, 30), (12, 31))
    month, day = month_days[q_zero]
    return date(year, month, day)


def _merge_disclosure_fields(
    base: dict[str, float | None],
    incoming: dict[str, float | None],
) -> dict[str, float | None]:
    merged = dict(base)
    for k, v in incoming.items():
        if v is not None:
            merged[k] = v
    return merged


def _extract_quarter_flow(
    end_date: date,
    field: str,
    as_of_state: dict[date, dict[str, float | None]],
) -> float | None:
    cur_map = as_of_state.get(end_date)
    ytd = cur_map.get(field) if cur_map is not None else None
    if ytd is None:
        return None
    if end_date.month == _Q1_MONTH:
        return ytd
    prev_q = _prev_quarter_end(end_date)
    prev_map = as_of_state.get(prev_q) if prev_q is not None else None
    prev_ytd = prev_map.get(field) if prev_map is not None else None
    if prev_ytd is None:
        return None
    return ytd - prev_ytd


def _extract_ttm_flow(
    end_date: date,
    field: str,
    as_of_state: dict[date, dict[str, float | None]],
) -> float | None:
    cur_map = as_of_state.get(end_date)
    ytd = cur_map.get(field) if cur_map is not None else None
    if ytd is None:
        return None
    if end_date.month == _FY_MONTH:
        return ytd
    fy_prev_map = as_of_state.get(_prior_fiscal_year_end(end_date))
    same_prev_map = as_of_state.get(_prior_year_same_quarter(end_date))
    if fy_prev_map is None or same_prev_map is None:
        return None
    fy_prev = fy_prev_map.get(field)
    same_prev = same_prev_map.get(field)
    if fy_prev is None or same_prev is None:
        return None
    return ytd + fy_prev - same_prev


def _quarter_roe(
    end_date: date,
    as_of_state: dict[date, dict[str, float | None]],
) -> float | None:
    cur = as_of_state.get(end_date)
    if cur is None:
        return None
    q_roe_ind = cur.get("q_roe")
    if q_roe_ind is not None:
        return q_roe_ind
    np_q = _extract_quarter_flow(end_date, "net_profit_parent", as_of_state)
    eq = cur.get("parent_equity")
    if np_q is not None and eq is not None and eq > 0.0:
        return np_q / eq
    return None


def _build_fina_lookup(
    fina_indicator: pl.DataFrame | None,
    catalog_store: LakeCatalogStore | None,
) -> tuple[
    dict[int, list[tuple[date, date, dict[str, float | None]]]],
    int,
    dict[str, int],
    int,
]:
    if fina_indicator is None or fina_indicator.is_empty():
        return {}, 0, {}, 0

    normalized_fina = fina_indicator
    renames = {
        old: new
        for old, new in (
            ("end_date", "period_end_date"),
            ("f_ann_date", "first_ann_date"),
        )
        if old in normalized_fina.columns and new not in normalized_fina.columns
    }
    if renames:
        normalized_fina = normalized_fina.rename(renames)

    dedup = deduplicate_financial_disclosures(
        normalized_fina,
        catalog_store=catalog_store,
        dataset_key="fin_metric_vintages",
        include_statement_type=False,
        numeric_columns=FINA_INDICATOR_CORE_COLUMNS,
    )
    by_inst: dict[int, list[tuple[date, date, dict[str, float | None]]]] = defaultdict(
        list
    )
    for row in dedup.frame.iter_rows(named=True):
        iid = int(row["instrument_id"])
        end_d = _parse_date(row.get("period_end_date"))
        eff_ann = _parse_date(row.get("first_ann_date")) or _parse_date(
            row.get("ann_date")
        )
        if end_d is None or eff_ann is None:
            continue
        vals: dict[str, float | None] = {}
        for col in FINA_INDICATOR_CORE_COLUMNS:
            if col not in row:
                continue
            num = _as_float(row.get(col))
            if num is not None and col in _FINA_PCT_COLUMNS:
                num = num / 100.0
            vals[col] = num
        by_inst[iid].append((eff_ann, end_d, vals))

    for entries in by_inst.values():
        entries.sort(key=lambda item: (item[0], item[1]))
    return (
        by_inst,
        dedup.erased_field_count,
        dedup.erased_fields_by_column,
        dedup.dropped_null_date_rows,
    )


def _compute_8q_stability(
    end_d: date,
    as_of_state: dict[date, dict[str, float | None]],
) -> tuple[float | None, float | None, float | None]:
    q_idx = _quarter_index(end_d)
    if q_idx is None:
        return None, None, None

    q_dates = [
        _end_date_from_quarter_index(q_idx - offset)
        for offset in range(_MIN_STABILITY_QUARTERS - 1, -1, -1)
    ]
    roe_series: list[float] = []
    roe_pairs_x: list[float] = []
    roe_pairs_y: list[float] = []
    growth_pairs_x: list[float] = []
    growth_pairs_y: list[float] = []

    for qd in q_dates:
        prior_qd = _prior_year_same_quarter(qd)
        rq = _quarter_roe(qd, as_of_state)
        if rq is not None:
            roe_series.append(rq)
            rq_prev = _quarter_roe(prior_qd, as_of_state)
            if rq_prev is not None:
                roe_pairs_x.append(rq)
                roe_pairs_y.append(rq - rq_prev)
        r_yoy = _yoy_growth(
            _extract_quarter_flow(qd, "total_revenue", as_of_state),
            _extract_quarter_flow(prior_qd, "total_revenue", as_of_state),
        )
        n_yoy = _yoy_growth(
            _extract_quarter_flow(qd, "net_profit_parent", as_of_state),
            _extract_quarter_flow(prior_qd, "net_profit_parent", as_of_state),
        )
        if r_yoy is not None and n_yoy is not None:
            growth_pairs_x.append(r_yoy)
            growth_pairs_y.append(n_yoy)

    roe_stab_8q: float | None = None
    earn_smooth_8q: float | None = None
    growth_stab_8q: float | None = None
    if len(roe_series) == _MIN_STABILITY_QUARTERS:
        std_val = _sample_std(roe_series)
        roe_stab_8q = -std_val if std_val is not None else None
    if len(roe_pairs_x) == _MIN_STABILITY_QUARTERS:
        corr_val = _pearson_corr(roe_pairs_x, roe_pairs_y)
        earn_smooth_8q = -corr_val if corr_val is not None else None
    if len(growth_pairs_x) == _MIN_STABILITY_QUARTERS:
        growth_stab_8q = _pearson_corr(growth_pairs_x, growth_pairs_y)
    return roe_stab_8q, earn_smooth_8q, growth_stab_8q


def _rolling_4q_mean(
    end_d: date,
    field: str,
    as_of_state: dict[date, dict[str, float | None]],
) -> float | None:
    """Compute strict 4-quarter trailing mean of a balance-sheet stock column."""
    q_idx = _quarter_index(end_d)
    if q_idx is None:
        return None
    vals: list[float] = []
    for offset in (3, 2, 1, 0):
        q_end = _end_date_from_quarter_index(q_idx - offset)
        q_map = as_of_state.get(q_end)
        val = q_map.get(field) if q_map is not None else None
        if val is None:
            return None
        vals.append(val)
    mean_val = sum(vals) / 4.0
    return mean_val if mean_val > 0.0 else None


def _extract_quarter_and_ttm_flows(
    end_d: date,
    as_of_state: dict[date, dict[str, float | None]],
) -> dict[str, float | None]:
    cur = as_of_state.get(end_d, {})
    net_profit_q = _extract_quarter_flow(end_d, "net_profit_parent", as_of_state)
    net_profit_ttm = _extract_ttm_flow(end_d, "net_profit_parent", as_of_state)
    total_shares = cur.get("total_shares")
    # local-215 D1.2: compute eps_ttm strictly as net_profit_ttm / total_shares
    # (never sum 4 unadjusted basic_eps across splits/bonus shares).
    eps_ttm = (
        net_profit_ttm / total_shares
        if (
            net_profit_ttm is not None
            and total_shares is not None
            and total_shares > 0.0
        )
        else None
    )
    if net_profit_q is not None and total_shares is not None and total_shares > 0.0:
        eps_q: float | None = net_profit_q / total_shares
    else:
        eps_q = _extract_quarter_flow(end_d, "basic_eps", as_of_state)
        if eps_q is None:
            eps_q = _extract_quarter_flow(end_d, "eps", as_of_state)
    # Prefer direct single-quarter q_dtprofit (RMB yuan) when available.
    q_dtprofit_direct = cur.get("q_dtprofit")
    deducted_net_profit_q = (
        q_dtprofit_direct
        if q_dtprofit_direct is not None
        else _extract_quarter_flow(end_d, "profit_dedt", as_of_state)
    )
    return {
        "revenue_q": _extract_quarter_flow(end_d, "total_revenue", as_of_state),
        "op_profit_q": _extract_quarter_flow(end_d, "operating_profit", as_of_state),
        "net_profit_q": net_profit_q,
        "ocf_q": _extract_quarter_flow(end_d, "operating_cash_flow", as_of_state),
        "eps_q": eps_q,
        "deducted_net_profit_q": deducted_net_profit_q,
        "fcff_q": _extract_quarter_flow(end_d, "fcff", as_of_state),
        "revenue_ttm": _extract_ttm_flow(end_d, "total_revenue", as_of_state),
        "op_profit_ttm": _extract_ttm_flow(end_d, "operating_profit", as_of_state),
        "net_profit_ttm": net_profit_ttm,
        "ocf_ttm": _extract_ttm_flow(end_d, "operating_cash_flow", as_of_state),
        "eps_ttm": eps_ttm,
        "deducted_net_profit_ttm": _extract_ttm_flow(end_d, "profit_dedt", as_of_state),
        "fcff_ttm": _extract_ttm_flow(end_d, "fcff", as_of_state),
    }


def _extract_yoy_metrics(
    end_d: date,
    flows: dict[str, float | None],
    cur: dict[str, float | None],
    as_of_state: dict[date, dict[str, float | None]],
) -> dict[str, float | None]:
    prior_same_q = _prior_year_same_quarter(end_d)
    prior_map = as_of_state.get(prior_same_q, {})
    rev_q, op_q = flows["revenue_q"], flows["op_profit_q"]
    np_q, eps_q = flows["net_profit_q"], flows["eps_q"]
    rev_q_prev = _extract_quarter_flow(prior_same_q, "total_revenue", as_of_state)
    op_q_prev = _extract_quarter_flow(prior_same_q, "operating_profit", as_of_state)
    np_q_prev = _extract_quarter_flow(prior_same_q, "net_profit_parent", as_of_state)
    # local-215 D1.2: causal single-quarter deducted profit YoY from q_dtprofit,
    # replacing Tushare's 100%-NULL q_dtprofit_yoy column.
    q_dtprofit_yoy = _yoy_growth(cur.get("q_dtprofit"), prior_map.get("q_dtprofit"))
    pdedt_flow_yoy = _yoy_growth(
        _extract_quarter_flow(end_d, "profit_dedt", as_of_state),
        _extract_quarter_flow(prior_same_q, "profit_dedt", as_of_state),
    )
    prior_share = prior_map.get("total_shares")
    if np_q_prev is not None and prior_share is not None and prior_share > 0.0:
        eps_q_prev: float | None = np_q_prev / prior_share
    else:
        eps_q_prev = _extract_quarter_flow(prior_same_q, "basic_eps", as_of_state)
        if eps_q_prev is None:
            eps_q_prev = _extract_quarter_flow(prior_same_q, "eps", as_of_state)

    roe_q_val = _quarter_roe(end_d, as_of_state)
    roe_q_prev = _quarter_roe(prior_same_q, as_of_state)
    op_lev_yoy = (
        (op_q - op_q_prev) / (rev_q - rev_q_prev)
        if (
            op_q is not None
            and op_q_prev is not None
            and rev_q is not None
            and rev_q_prev is not None
            and (rev_q - rev_q_prev) != 0.0
        )
        else None
    )
    rev_yoy = _yoy_growth(rev_q, rev_q_prev)
    np_yoy = _yoy_growth(np_q, np_q_prev)
    pdedt_yoy = (
        q_dtprofit_yoy
        if q_dtprofit_yoy is not None
        else (
            pdedt_flow_yoy if pdedt_flow_yoy is not None else cur.get("q_dtprofit_yoy")
        )
    )
    np_yoy_fallback = (
        cur.get("q_netprofit_yoy")
        if cur.get("q_netprofit_yoy") is not None
        else cur.get("q_profit_yoy")
    )
    return {
        "roe_q": roe_q_val,
        "revenue_yoy_q": rev_yoy if rev_yoy is not None else cur.get("q_sales_yoy"),
        "net_profit_yoy_q": np_yoy if np_yoy is not None else np_yoy_fallback,
        "op_profit_yoy_q": _yoy_growth(op_q, op_q_prev),
        "deducted_net_profit_yoy_q": pdedt_yoy,
        "eps_yoy_q": _yoy_growth(eps_q, eps_q_prev),
        "roe_delta_yoy": (
            roe_q_val - roe_q_prev
            if (roe_q_val is not None and roe_q_prev is not None)
            else None
        ),
        "operating_leverage_yoy": op_lev_yoy,
    }


def _build_single_ttm_row(
    *,
    iid: int,
    item: tuple[date, str, date | None, date | None, dict[str, float | None]],
    eff_ann: date,
    avail_d: date,
    as_of_state: dict[date, dict[str, float | None]],
) -> dict[str, object]:
    end_d, _ticker, f_ann, ann, _vals = item
    cur = as_of_state.get(end_d, {})
    flows = _extract_quarter_and_ttm_flows(end_d, as_of_state)
    yoy = _extract_yoy_metrics(end_d, flows, cur, as_of_state)

    total_assets = cur.get("total_assets")
    total_liabilities = cur.get("total_liabilities")
    rev_ttm = flows["revenue_ttm"]
    np_ttm = flows["net_profit_ttm"]

    # local-215 D1.2: strict 4-quarter rolling denominator; never fall back to
    # YTD ROE/ROA when fewer than 4 trailing quarters of equity/assets exist.
    mean_equity_4q = _rolling_4q_mean(end_d, "parent_equity", as_of_state)
    roe_ttm_val = (
        np_ttm / mean_equity_4q
        if (np_ttm is not None and mean_equity_4q is not None)
        else None
    )
    mean_assets_4q = _rolling_4q_mean(end_d, "total_assets", as_of_state)
    roa_ttm_val = (
        np_ttm / mean_assets_4q
        if (np_ttm is not None and mean_assets_4q is not None)
        else None
    )
    debt_to_assets = cur.get("debt_to_assets")
    if (
        debt_to_assets is None
        and total_liabilities is not None
        and total_assets is not None
        and total_assets > 0.0
    ):
        debt_to_assets = total_liabilities / total_assets
    net_margin = cur.get("netprofit_margin")
    if (
        net_margin is None
        and np_ttm is not None
        and rev_ttm is not None
        and rev_ttm != 0.0
    ):
        net_margin = np_ttm / rev_ttm

    roe_stab_8q, earn_smooth_8q, growth_stab_8q = _compute_8q_stability(
        end_d, as_of_state
    )

    return {
        "instrument_id": iid,
        "period_end_date": end_d,
        "first_ann_date": f_ann or eff_ann,
        "ann_date": ann or eff_ann,
        "available_date": avail_d,
        **flows,
        **yoy,
        "roe_ttm": roe_ttm_val,
        "roa_ttm": roa_ttm_val,
        "gross_margin": cur.get("grossprofit_margin"),
        "net_margin": net_margin,
        "debt_to_assets": debt_to_assets,
        "current_ratio": cur.get("current_ratio"),
        "bps": cur.get("bps"),
        "ocf_per_share": cur.get("ocfps"),
        "roe_stability_8q": roe_stab_8q,
        "earnings_smoothness_8q": earn_smooth_8q,
        "growth_stability_8q": growth_stab_8q,
    }


def _is_period_affected_by_restatement(target_end: date, updated_end: date) -> bool:
    """Return True if ``target_end`` Q/TTM/YoY/8Q metrics depend on ``updated_end``."""
    if updated_end >= target_end:
        return False
    if updated_end in {
        _prev_quarter_end(target_end),
        _prior_fiscal_year_end(target_end),
        _prior_year_same_quarter(target_end),
        _prev_quarter_end(_prior_year_same_quarter(target_end)),
    }:
        return True
    target_idx = _quarter_index(target_end)
    updated_idx = _quarter_index(updated_end)
    if target_idx is not None and updated_idx is not None:
        # 8Q stability references [q-7..q], their YoY prior year [q-11..q-4],
        # and prev-quarter flow diff [q-12].
        return 0 < target_idx - updated_idx <= _MIN_STABILITY_QUARTERS + 4
    return False


def _select_emission_end_dates(
    updated_ends: set[date],
    active_end_dates: set[date],
) -> list[date]:
    """Return sorted periods to emit, refreshing affected and latest active periods."""
    emit_ends: set[date] = set(updated_ends)
    latest_active = max(active_end_dates)
    for active_d in active_end_dates:
        if active_d in emit_ends:
            continue
        if active_d == latest_active or any(
            _is_period_affected_by_restatement(active_d, u)
            for u in updated_ends
            if u < active_d
        ):
            emit_ends.add(active_d)
    return sorted(emit_ends)


def _compute_instrument_ttm_rows(
    iid: int,
    disclosures: list[
        tuple[date, date, str, date | None, date | None, dict[str, float | None]]
    ],
    fina_entries: list[tuple[date, date, dict[str, float | None]]],
    reference_store: ReferenceReaderPort | None,
    exchange: str,
) -> list[dict[str, object]]:
    """Build strictly causal PIT rows for one instrument by announcement date."""
    by_ann: dict[
        date,
        list[tuple[date, str, date | None, date | None, dict[str, float | None]]],
    ] = defaultdict(list)
    earliest_stmt_ann: dict[date, date] = {}
    for eff_ann, end_d, ts_code, f_ann, ann, vals in disclosures:
        by_ann[eff_ann].append((end_d, ts_code, f_ann, ann, vals))
        prev_earliest = earliest_stmt_ann.get(end_d)
        if prev_earliest is None or eff_ann < prev_earliest:
            earliest_stmt_ann[end_d] = eff_ann

    fina_by_ann: dict[date, list[tuple[date, dict[str, float | None]]]] = defaultdict(
        list
    )
    for f_eff_ann, f_end_d, f_vals in fina_entries:
        # local-215 D1.2: fina_indicator_vip visibility must be >= corresponding
        # periodic statement eff_ann_date so indicators never leak ahead of filings.
        stmt_ann = earliest_stmt_ann.get(f_end_d)
        clamped_ann = max(f_eff_ann, stmt_ann) if stmt_ann is not None else f_eff_ann
        fina_by_ann[clamped_ann].append((f_end_d, f_vals))

    as_of_state: dict[date, dict[str, float | None]] = {}
    active_end_dates: set[date] = set()
    ts_code_by_end: dict[date, str] = {}
    last_ts_code = disclosures[0][2] if disclosures else ""
    rows_out: list[dict[str, object]] = []

    for eff_ann in sorted(set(by_ann) | set(fina_by_ann)):
        updated_ends: set[date] = set()
        for f_end_d, f_vals in sorted(fina_by_ann.get(eff_ann, []), key=lambda x: x[0]):
            as_of_state[f_end_d] = _merge_disclosure_fields(
                as_of_state.get(f_end_d, {}), f_vals
            )
            updated_ends.add(f_end_d)

        day_meta: dict[
            date, tuple[date, str, date | None, date | None, dict[str, float | None]]
        ] = {}
        for item in sorted(by_ann.get(eff_ann, []), key=lambda x: x[0]):
            end_d, ts_code, _f_ann, _ann, vals = item
            as_of_state[end_d] = _merge_disclosure_fields(
                as_of_state.get(end_d, {}), vals
            )
            updated_ends.add(end_d)
            day_meta[end_d] = item
            if ts_code:
                ts_code_by_end[end_d] = ts_code
                last_ts_code = ts_code

        active_end_dates.update(updated_ends)
        avail_d = _resolve_available_date(eff_ann, reference_store, exchange=exchange)
        for end_d in _select_emission_end_dates(updated_ends, active_end_dates):
            item = day_meta.get(
                end_d,
                (end_d, ts_code_by_end.get(end_d, last_ts_code), eff_ann, eff_ann, {}),
            )
            rows_out.append(
                _build_single_ttm_row(
                    iid=iid,
                    item=item,
                    eff_ann=eff_ann,
                    avail_d=avail_d,
                    as_of_state=as_of_state,
                )
            )

    return rows_out


def build_financial_ttm(
    raw_statements: pl.DataFrame,
    *,
    fina_indicator: pl.DataFrame | None = None,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
    exchange: str = "SSE",
) -> FinancialTTMBuildResult:
    """
    Build strictly causal PIT ``equity_financial_ttm`` Parquet table.

    Parameters
    ----------
    raw_statements:
        Combined financial disclosures (income / balance / cashflow) carrying
        ``instrument_id``, ``ts_code``, ``end_date``, ``f_ann_date``/``ann_date``,
        optional ``report_type``/``update_flag``/``statement_type``, and numeric
        statement columns.
    fina_indicator:
        Optional Tushare ``fina_indicator`` frame providing core indicator
        columns (``profit_dedt``, ``fcff``, ``q_roe``, ``q_dtprofit_yoy``, etc.).
    reference_store:
        Optional :class:`ReferenceReaderPort` for calendar mapping
        (``available_date``).
    catalog_store:
        Optional :class:`LakeCatalogStore` for recording late-NULL backfill
        anomalies into ``dq_anomalies``.
    exchange:
        Exchange calendar key used for ``available_date`` mapping (default ``SSE``).

    """
    if raw_statements.is_empty():
        return FinancialTTMBuildResult(
            frame=empty_lake_frame("fin_metric_vintages"),
            erased_field_count=0,
            erased_fields_by_column={},
            dropped_null_date_rows=0,
        )

    # First deduplicate within each statement_type to catch same-statement NULL erasures
    per_stmt = deduplicate_financial_disclosures(
        raw_statements,
        catalog_store=catalog_store,
        dataset_key="fin_statement_vintages",
        include_statement_type=True,
    )
    # Merge income/balance/cashflow rows sharing (iid, period_end_date, eff_ann_date)
    # without counting cross-statement null slots as erasures.
    unified = deduplicate_financial_disclosures(
        per_stmt.frame,
        catalog_store=None,
        include_statement_type=False,
    )

    fina_lookup, fina_erased, fina_erased_cols, fina_dropped = _build_fina_lookup(
        fina_indicator, catalog_store
    )

    erased_cols = dict(per_stmt.erased_fields_by_column)
    for col, cnt in fina_erased_cols.items():
        erased_cols[col] = erased_cols.get(col, 0) + cnt
    total_erased = per_stmt.erased_field_count + fina_erased
    total_dropped = per_stmt.dropped_null_date_rows + fina_dropped

    by_inst: dict[
        int,
        list[tuple[date, date, str, date | None, date | None, dict[str, float | None]]],
    ] = defaultdict(list)

    for row in unified.frame.iter_rows(named=True):
        iid = int(row["instrument_id"])
        end_d = _parse_date(row.get("period_end_date"))
        f_ann = _parse_date(row.get("first_ann_date"))
        ann = _parse_date(row.get("ann_date"))
        eff_ann = _effective_disclosure_date(f_ann, ann, row.get("update_flag"))
        if end_d is None or eff_ann is None:
            continue
        vals = {
            col: _as_float(row.get(col)) for col in _RAW_NUMERIC_FIELDS if col in row
        }
        by_inst[iid].append(
            (eff_ann, end_d, str(row.get("ticker") or ""), f_ann, ann, vals)
        )

    all_rows: list[dict[str, object]] = []
    for iid in sorted(by_inst):
        all_rows.extend(
            _compute_instrument_ttm_rows(
                iid,
                by_inst[iid],
                fina_lookup.get(iid, []),
                reference_store,
                exchange,
            )
        )

    if not all_rows:
        return FinancialTTMBuildResult(
            frame=empty_lake_frame("fin_metric_vintages"),
            erased_field_count=total_erased,
            erased_fields_by_column=erased_cols,
            dropped_null_date_rows=total_dropped,
        )

    # Collapse multiple non-trading-day disclosures (e.g. Friday + Saturday)
    # mapping onto the same Monday available_date, keeping the latest row.
    deduped_by_pk: dict[tuple[object, object, object], dict[str, object]] = {}
    for row_rec in all_rows:
        pk_key = (
            row_rec["instrument_id"],
            row_rec["period_end_date"],
            row_rec["available_date"],
        )
        deduped_by_pk[pk_key] = row_rec
    raw_out = pl.DataFrame(
        list(deduped_by_pk.values()),
        schema=get_lake_schema("fin_metric_vintages"),
    )
    aligned = validate_and_align_frame("fin_metric_vintages", raw_out)
    return FinancialTTMBuildResult(
        frame=aligned,
        erased_field_count=total_erased,
        erased_fields_by_column=erased_cols,
        dropped_null_date_rows=total_dropped,
    )
