"""
SCD Type 2 ``_intervals`` chain projection, run-length compaction, and ``sw_pit``.

Single authoritative implementation shared by fetchers, offline migration (G5D),
and ``DataLakeDoctor`` validation (local-221 G5B-2):
- Known-effective-axis projection:
  ``effective_from = max(raw_effective_from, available_date)``
- Chain sealing within each group: ``prev.effective_to = next.effective_from``
- Degenerate interval pruning (``effective_from >= effective_to``)
- Non-null open-ended sentinel ``date(9999, 12, 31)``
- ``sw_pit`` continuous non-look-ahead industry taxonomy stitching ``sw_2014``
  (before 2021-12-13) and ``sw_2021`` (from 2021-12-13 onward)
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

__all__ = [
    "OPEN_ENDED_SENTINEL",
    "SW_2021_CUTOVER_DATE",
    "build_margin_eligibility_intervals",
    "build_security_status_intervals",
    "build_sw_pit_industry_intervals",
    "project_and_seal_intervals",
    "validate_intervals_invariants",
]

OPEN_ENDED_SENTINEL: Final[date] = date(9999, 12, 31)
SW_2021_CUTOVER_DATE: Final[date] = date(2021, 12, 13)


def _as_date(val: object) -> date | None:
    if isinstance(val, date):
        return val
    return None


def _prepare_interval_columns(frame: pl.DataFrame) -> pl.DataFrame:
    working = frame
    if "raw_effective_from" not in working.columns:
        working = working.with_columns(
            pl.col("effective_from").cast(pl.Date).alias("raw_effective_from")
        )
    if "available_date" not in working.columns:
        working = working.with_columns(
            pl.col("raw_effective_from").cast(pl.Date).alias("available_date")
        )
    if "effective_to" not in working.columns:
        working = working.with_columns(
            pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date).alias("effective_to")
        )
    return working.with_columns(
        pl.col("raw_effective_from").cast(pl.Date),
        pl.col("available_date").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date).fill_null(OPEN_ENDED_SENTINEL),
    ).with_columns(
        pl.max_horizontal(
            pl.col("raw_effective_from"),
            pl.col("available_date"),
        ).alias("effective_from")
    )


_WEEKEND_WEEKDAY: Final[int] = 5


def _next_weekday_strict(day: date) -> date:
    cur = day + timedelta(days=1)
    while cur.weekday() >= _WEEKEND_WEEKDAY:
        cur += timedelta(days=1)
    return cur


def _seal_group_intervals(
    rows: list[dict[str, Any]],
    payload_columns: Sequence[str],
) -> list[dict[str, Any]]:
    by_start: dict[date, dict[str, Any]] = {}
    for row in rows:
        ef = _as_date(row["effective_from"])
        if ef is None:
            continue
        raw_to = _as_date(row.get("effective_to")) or OPEN_ENDED_SENTINEL
        if ef >= raw_to:
            continue
        by_start[ef] = row
    ordered = [by_start[d] for d in sorted(by_start)]

    chain: list[dict[str, Any]] = []
    for idx, rec in enumerate(ordered):
        ef = _as_date(rec["effective_from"])
        if ef is None:
            continue
        raw_to = _as_date(rec.get("effective_to")) or OPEN_ENDED_SENTINEL
        next_ef = (
            _as_date(ordered[idx + 1]["effective_from"])
            if idx + 1 < len(ordered)
            else None
        )
        eff_to = (
            raw_to
            if next_ef is None
            else (next_ef if raw_to == OPEN_ENDED_SENTINEL else min(raw_to, next_ef))
        )
        if ef >= eff_to:
            continue
        payload = tuple(rec.get(c) for c in payload_columns)
        if (
            chain
            and tuple(chain[-1].get(c) for c in payload_columns) == payload
            and chain[-1]["effective_to"] == ef
        ):
            chain[-1]["effective_to"] = eff_to
            continue
        out_rec = dict(rec)
        out_rec["effective_from"] = ef
        out_rec["effective_to"] = eff_to
        chain.append(out_rec)
    return chain


def project_and_seal_intervals(
    frame: pl.DataFrame,
    *,
    group_columns: Sequence[str],
    payload_columns: Sequence[str],
) -> pl.DataFrame:
    """
    Project intervals onto ``max(raw_effective_from, available_date)`` and chain-seal.

    Ensures within each ``group_columns`` tuple:
    1. Strictly increasing ``effective_from``
    2. Zero overlap: ``prev.effective_to <= next.effective_from``
    3. Adjacent identical payload segments are coalesced
    4. Open-ended trailing intervals carry non-null ``date(9999, 12, 31)``
    """
    out_cols = [
        *group_columns,
        *payload_columns,
        "raw_effective_from",
        "effective_from",
        "effective_to",
        "available_date",
    ]
    if frame.is_empty():
        return frame.select([c for c in out_cols if c in frame.columns])

    working = _prepare_interval_columns(frame)
    grouped: dict[tuple[object, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in working.sort(
        [*group_columns, "effective_from", "raw_effective_from", "available_date"]
    ).iter_rows(named=True):
        if _as_date(row.get("effective_from")) is None:
            continue
        grouped[tuple(row[c] for c in group_columns)].append(row)

    sealed_rows: list[dict[str, Any]] = []
    for key in sorted(grouped):
        sealed_rows.extend(_seal_group_intervals(grouped[key], payload_columns))

    if not sealed_rows:
        return working.head(0).select([c for c in out_cols if c in working.columns])
    schema = {c: working.schema[c] for c in out_cols if c in working.columns}
    return pl.DataFrame(sealed_rows, schema=schema)


def _stitch_sw_pit_segments(
    sealed_2014: pl.DataFrame | None,
    sealed_2021: pl.DataFrame | None,
    payload_cols: tuple[str, ...],
) -> pl.DataFrame | None:
    pit_parts: list[pl.DataFrame] = []
    if sealed_2014 is not None and not sealed_2014.is_empty():
        pre_cutover = sealed_2014.filter(
            pl.col("effective_from") < SW_2021_CUTOVER_DATE
        ).with_columns(
            pl.lit("sw_pit").alias("taxonomy"),
            pl.min_horizontal(
                pl.col("effective_to"),
                pl.lit(SW_2021_CUTOVER_DATE, dtype=pl.Date),
            ).alias("effective_to"),
        )
        if not pre_cutover.is_empty():
            pit_parts.append(pre_cutover)
    if sealed_2021 is not None and not sealed_2021.is_empty():
        post_cutover = sealed_2021.with_columns(
            pl.lit("sw_pit").alias("taxonomy"),
            pl.max_horizontal(
                pl.col("effective_from"),
                pl.lit(SW_2021_CUTOVER_DATE, dtype=pl.Date),
            ).alias("effective_from"),
            pl.max_horizontal(
                pl.col("available_date"),
                pl.lit(SW_2021_CUTOVER_DATE, dtype=pl.Date),
            ).alias("available_date"),
        ).filter(pl.col("effective_from") < pl.col("effective_to"))
        if not post_cutover.is_empty():
            pit_parts.append(post_cutover)
    if not pit_parts:
        return None
    sealed_pit = project_and_seal_intervals(
        pl.concat(pit_parts, how="diagonal_relaxed"),
        group_columns=("taxonomy", "instrument_id"),
        payload_columns=payload_cols,
    )
    return None if sealed_pit.is_empty() else sealed_pit


def build_sw_pit_industry_intervals(
    sw_2014_frame: pl.DataFrame,
    sw_2021_frame: pl.DataFrame,
) -> pl.DataFrame:
    """
    Build ``ref_industry_intervals`` carrying ``sw_2014``, ``sw_2021``, ``sw_pit``.

    - ``sw_2014``: projected and chain-sealed Shenwan 2014 intervals
    - ``sw_2021``: projected and chain-sealed Shenwan 2021 intervals
      (``available_date >= 2021-12-13``)
    - ``sw_pit``: continuous non-look-ahead taxonomy using ``sw_2014`` strictly
      before ``2021-12-13`` and transitioning seamlessly to ``sw_2021`` on
      ``2021-12-13`` (never retroactively leaking 2021 taxonomy into pre-2021 dates)
    """
    payload_cols = ("l1_code", "l2_code", "l3_code")
    parts: list[pl.DataFrame] = []

    sealed_2014: pl.DataFrame | None = None
    if not sw_2014_frame.is_empty():
        sealed_2014 = project_and_seal_intervals(
            sw_2014_frame.with_columns(pl.lit("sw_2014").alias("taxonomy")),
            group_columns=("taxonomy", "instrument_id"),
            payload_columns=payload_cols,
        )
        if not sealed_2014.is_empty():
            parts.append(sealed_2014)

    sealed_2021: pl.DataFrame | None = None
    if not sw_2021_frame.is_empty():
        df21 = sw_2021_frame.with_columns(
            pl.lit("sw_2021").alias("taxonomy"),
            pl.max_horizontal(
                pl.col("available_date").cast(pl.Date)
                if "available_date" in sw_2021_frame.columns
                else pl.col("effective_from").cast(pl.Date),
                pl.lit(SW_2021_CUTOVER_DATE, dtype=pl.Date),
            ).alias("available_date"),
        )
        sealed_2021 = project_and_seal_intervals(
            df21,
            group_columns=("taxonomy", "instrument_id"),
            payload_columns=payload_cols,
        )
        if not sealed_2021.is_empty():
            parts.append(sealed_2021)

    sealed_pit = _stitch_sw_pit_segments(sealed_2014, sealed_2021, payload_cols)
    if sealed_pit is not None:
        parts.append(sealed_pit)

    if not parts:
        return pl.DataFrame(
            schema={
                "taxonomy": pl.String,
                "instrument_id": pl.Int64,
                "l1_code": pl.String,
                "l2_code": pl.String,
                "l3_code": pl.String,
                "raw_effective_from": pl.Date,
                "effective_from": pl.Date,
                "effective_to": pl.Date,
                "available_date": pl.Date,
            }
        )
    return pl.concat(parts, how="diagonal_relaxed").sort(
        ["instrument_id", "effective_from", "taxonomy"]
    )


def build_security_status_intervals(
    daily_status_rows: pl.DataFrame,
) -> pl.DataFrame:
    """
    Run-length compact daily status rows into SCD2 intervals.

    Produces chain-sealed non-overlapping ``ref_security_status_intervals`` with
    ``effective_to = date(9999, 12, 31)`` on active trailing segments.
    """
    schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument_id": pl.Int64,
        "historical_name": pl.String,
        "is_st": pl.Boolean,
        "status_reason": pl.String,
        "raw_effective_from": pl.Date,
        "effective_from": pl.Date,
        "effective_to": pl.Date,
        "available_date": pl.Date,
    }
    if daily_status_rows.is_empty():
        return pl.DataFrame(schema=schema)

    working = daily_status_rows
    if "historical_name" not in working.columns:
        working = working.with_columns(
            pl.lit(None, dtype=pl.String).alias("historical_name")
        )
    if "status_reason" not in working.columns:
        working = working.with_columns(
            pl.lit(None, dtype=pl.String).alias("status_reason")
        )
    if "available_date" not in working.columns:
        date_col = (
            "effective_from" if "effective_from" in working.columns else "trade_date"
        )
        working = working.with_columns(
            pl.col(date_col).cast(pl.Date).alias("available_date")
        )
    if "raw_effective_from" not in working.columns:
        date_col = (
            "effective_from" if "effective_from" in working.columns else "trade_date"
        )
        working = working.with_columns(
            pl.col(date_col).cast(pl.Date).alias("raw_effective_from")
        )
    if "effective_from" not in working.columns:
        working = working.with_columns(
            pl.col("raw_effective_from").cast(pl.Date).alias("effective_from")
        )
    if "effective_to" not in working.columns:
        working = working.with_columns(
            pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date).alias("effective_to")
        )

    working = working.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("is_st").cast(pl.Boolean).fill_null(False),
    )
    return project_and_seal_intervals(
        working,
        group_columns=("instrument_id",),
        payload_columns=("historical_name", "is_st", "status_reason"),
    )


def _derive_next_open_available_dates(
    raw_series: pl.Series,
    reference_store: ReferenceReaderPort | None,
    exchange: str,
) -> pl.Series:
    avail_map: dict[date, date] = {}
    for d in raw_series.unique().to_list():
        if isinstance(d, date):
            if reference_store is not None:
                try:
                    avail_map[d] = reference_store.first_trading_day_strictly_after(
                        d, exchange=exchange
                    )
                    continue
                except LookupError:
                    pass
            avail_map[d] = _next_weekday_strict(d)
    avail_vals = [
        avail_map[d] if isinstance(d, date) else None for d in raw_series.to_list()
    ]
    return pl.Series("available_date", avail_vals, dtype=pl.Date)


def build_margin_eligibility_intervals(
    daily_eligibility_rows: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    exchange: str = "SSE",
) -> pl.DataFrame:
    """
    Run-length compact daily margin eligibility flags into SCD2 intervals.

    Accepts ``(instrument_id, trade_date/effective_from, is_margin_buy_eligible,
    is_short_sell_eligible[, available_date])``.
    """
    schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument_id": pl.Int64,
        "is_margin_buy_eligible": pl.Boolean,
        "is_short_sell_eligible": pl.Boolean,
        "raw_effective_from": pl.Date,
        "effective_from": pl.Date,
        "effective_to": pl.Date,
        "available_date": pl.Date,
    }
    if daily_eligibility_rows.is_empty():
        return pl.DataFrame(schema=schema)

    working = daily_eligibility_rows
    if "raw_effective_from" not in working.columns:
        date_col = (
            "effective_from" if "effective_from" in working.columns else "trade_date"
        )
        working = working.with_columns(
            pl.col(date_col).cast(pl.Date).alias("raw_effective_from")
        )
    if "available_date" not in working.columns:
        working = working.with_columns(
            _derive_next_open_available_dates(
                working.get_column("raw_effective_from"), reference_store, exchange
            )
        )
    if "effective_from" not in working.columns:
        working = working.with_columns(
            pl.max_horizontal(
                pl.col("raw_effective_from"), pl.col("available_date")
            ).alias("effective_from")
        )
    if "effective_to" not in working.columns:
        working = working.with_columns(
            pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date).alias("effective_to")
        )
    if "is_short_sell_eligible" not in working.columns:
        working = working.with_columns(
            pl.col("is_margin_buy_eligible")
            .cast(pl.Boolean)
            .fill_null(False)
            .alias("is_short_sell_eligible")
        )
    working = working.with_columns(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("is_margin_buy_eligible").cast(pl.Boolean).fill_null(False),
        pl.col("is_short_sell_eligible").cast(pl.Boolean).fill_null(False),
    )
    return project_and_seal_intervals(
        working,
        group_columns=("instrument_id",),
        payload_columns=("is_margin_buy_eligible", "is_short_sell_eligible"),
    )


def validate_intervals_invariants(
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    group_columns: Sequence[str],
) -> list[str]:
    """
    Verify ``_intervals`` invariants for ``DataLakeDoctor``:

    1. Non-null ``effective_from``, ``effective_to``, ``available_date``
    2. Strictly positive span ``effective_from < effective_to``
    3. Zero overlap within each group (``prev.effective_to <= next.effective_from``)
    4. No open-ended NULL ``effective_to`` (must use ``date(9999, 12, 31)``)
    """
    if frame.is_empty():
        return []
    errors: list[str] = []
    for col in ("effective_from", "effective_to", "available_date"):
        if col not in frame.columns:
            errors.append(f"{dataset_key}: missing required interval column {col!r}")
            return errors
        null_cnt = frame.get_column(col).null_count()
        if null_cnt > 0:
            errors.append(
                f"{dataset_key}: interval column {col!r} has {null_cnt} null value(s) "
                "(open-ended intervals must use sentinel 9999-12-31)"
            )
    if errors:
        return errors

    bad_span = frame.filter(pl.col("effective_from") >= pl.col("effective_to")).height
    if bad_span > 0:
        errors.append(
            f"{dataset_key}: {bad_span} degenerate interval(s) "
            "with effective_from >= effective_to"
        )

    ordered = frame.sort([*group_columns, "effective_from", "effective_to"])
    overlaps = ordered.with_columns(
        pl.col("effective_to")
        .shift(1)
        .over(list(group_columns))
        .alias("_prev_effective_to")
    ).filter(
        pl.col("_prev_effective_to").is_not_null()
        & (pl.col("effective_from") < pl.col("_prev_effective_to"))
    )
    if overlaps.height > 0:
        errors.append(
            f"{dataset_key}: {overlaps.height} overlapping interval(s) "
            f"detected on {list(group_columns)}"
        )
    return errors
