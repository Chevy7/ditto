"""Shared PIT-safe Tier 1 Lake and Tier 2 StateControlStore query helpers."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final, Literal, cast

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "count_limit_list_on_date",
    "extract_fred_series",
    "get_instrument_master",
    "latest_visible_date",
    "load_instrument_master",
    "normalize_usd_billions",
    "normalize_yield_decimal",
    "query_recent_with_fallback",
    "resolve_default_clock",
    "resolve_latest_watermark_clock",
    "safe_float",
    "safe_int",
    "subtract_years",
]

type _AssetClassLiteral = Literal["stock", "etf", "index", "futures"]

_VALID_ASSET_CLASSES: Final[frozenset[str]] = frozenset(
    {"stock", "etf", "index", "futures"}
)
_LIMIT_UP_TOKENS: Final[frozenset[str]] = frozenset({"U", "UP", "LIMIT_UP"})
_LIMIT_DOWN_TOKENS: Final[frozenset[str]] = frozenset({"D", "DOWN", "LIMIT_DOWN"})
_LIMIT_BROKEN_TOKENS: Final[frozenset[str]] = frozenset({"Z", "BROKEN", "ZHA"})
_MILLION_SERIES_IDS: Final[frozenset[str]] = frozenset({"WALCL", "WTREGEN"})
_PERCENT_FALLBACK_THRESHOLD: Final[float] = 0.25
_PERCENT_DIVISOR: Final[float] = 100.0
_MILLIONS_PER_BILLION: Final[float] = 1000.0
_BILLIONS_PER_TRILLION: Final[float] = 1000.0
_LEAP_MONTH: Final[int] = 2
_LEAP_DAY: Final[int] = 29


def safe_float(value: object) -> float | None:
    """Convert numeric scalar to finite ``float`` or return ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        converted = float(value)
        return converted if math.isfinite(converted) else None
    return None


def safe_int(value: object) -> int | None:
    """Convert integer-compatible scalar to ``int`` or return ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    return None


def subtract_years(day: date, years: int) -> date:
    """Subtract calendar ``years`` from ``day``, clamping Feb 29 to Feb 28."""
    target_year = day.year - years
    if day.month == _LEAP_MONTH and day.day == _LEAP_DAY:
        try:
            return date(target_year, _LEAP_MONTH, _LEAP_DAY)
        except ValueError:
            return date(target_year, _LEAP_MONTH, _LEAP_DAY - 1)
    return date(target_year, day.month, day.day)


def resolve_default_clock(
    control_store: StateControlStore,
    dataset_keys: Sequence[str],
    *,
    clock: QueryClock | None,
) -> QueryClock | None:
    """Return explicit ``clock`` or first available watermark date at ``POST_CLOSE``."""
    if clock is not None:
        return clock
    for key in dataset_keys:
        wm = control_store.get_watermark(key)
        if wm is not None and wm.latest_business_date is not None:
            return QueryClock.post_close(wm.latest_business_date)
    return None


def resolve_latest_watermark_clock(
    control_store: StateControlStore,
    dataset_keys: Sequence[str],
    *,
    clock: QueryClock | None,
) -> QueryClock | None:
    """Return explicit ``clock`` or max watermark date across ``dataset_keys``."""
    if clock is not None:
        return clock
    latest_dates: list[date] = []
    for key in dataset_keys:
        wm = control_store.get_watermark(key)
        if wm is not None and wm.latest_business_date is not None:
            latest_dates.append(wm.latest_business_date)
    if not latest_dates:
        return None
    return QueryClock.post_close(max(latest_dates))


def _parse_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    return date.fromisoformat(str(raw))


def _row_to_instrument_master(row: sqlite3.Row) -> InstrumentMasterRow:
    raw_asset_class = str(row["asset_class"])
    asset_class: _AssetClassLiteral = (
        cast(_AssetClassLiteral, raw_asset_class)
        if raw_asset_class in _VALID_ASSET_CLASSES
        else "stock"
    )
    return InstrumentMasterRow(
        instrument_id=int(row["instrument_id"]),
        ts_code=str(row["ts_code"]),
        ticker=str(row["ticker"]),
        name=str(row["name"]),
        asset_class=asset_class,
        exchange=str(row["exchange"]),
        board=str(row["board"]) if row["board"] is not None else None,
        list_date=_parse_optional_date(row["list_date"]),
        delist_date=_parse_optional_date(row["delist_date"]),
        is_active=bool(row["is_active"]),
        etf_category=(
            str(row["etf_category"]) if row["etf_category"] is not None else None
        ),
        settlement_cycle=(
            int(row["settlement_cycle"])
            if row["settlement_cycle"] is not None
            else None
        ),
        limit_pct=(float(row["limit_pct"]) if row["limit_pct"] is not None else None),
        nav_lag_days=(
            int(row["nav_lag_days"]) if row["nav_lag_days"] is not None else None
        ),
    )


def get_instrument_master(
    control_store: StateControlStore,
    instrument_id: int,
) -> InstrumentMasterRow | None:
    """Read one ``instrument_master`` row from Tier 2 SQLite in read-only mode."""
    uri = f"file:{control_store.db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT
                instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                list_date, delist_date, is_active, etf_category, settlement_cycle,
                limit_pct, nav_lag_days
            FROM instrument_master
            WHERE instrument_id = ?
            """,
            (instrument_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_instrument_master(row)


def load_instrument_master(
    control_store: StateControlStore,
    *,
    instrument_ids: Sequence[int] | None = None,
    asset_class: str | None = None,
    is_active: bool | None = None,
) -> list[InstrumentMasterRow]:
    """Load ``instrument_master`` rows from Tier 2 SQLite in read-only mode."""
    active_flag = None if is_active is None else (1 if is_active else 0)
    uri = f"file:{control_store.db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                list_date, delist_date, is_active, etf_category, settlement_cycle,
                limit_pct, nav_lag_days
            FROM instrument_master
            WHERE (? IS NULL OR asset_class = ?)
              AND (? IS NULL OR is_active = ?)
            ORDER BY instrument_id ASC
            """,
            (asset_class, asset_class, active_flag, active_flag),
        ).fetchall()
    finally:
        conn.close()
    parsed = [_row_to_instrument_master(row) for row in rows]
    if instrument_ids is None:
        return parsed
    allowed = {int(iid) for iid in instrument_ids}
    return [row for row in parsed if row.instrument_id in allowed]


def normalize_yield_decimal(value: float, unit: str | None = None) -> float:
    """Normalize a bond/real yield observation into decimal fraction (0.04 = 4%)."""
    if unit is not None:
        lower = unit.strip().lower()
        if "%" in lower or "percent" in lower or "pct" in lower:
            return value / _PERCENT_DIVISOR
        if "decimal" in lower or "ratio" in lower:
            return value
    if abs(value) >= _PERCENT_FALLBACK_THRESHOLD:
        return value / _PERCENT_DIVISOR
    return value


def normalize_usd_billions(
    value: float,
    *,
    series_id: str | None = None,
    unit: str | None = None,
) -> float:
    """Normalize Fed liquidity series (WALCL/WTREGEN/RRPONTSYD) into billions USD."""
    if unit is not None:
        lower = unit.strip().lower()
        if "百万" in lower or "million" in lower:
            return value / _MILLIONS_PER_BILLION
        if "十亿" in lower or "billion" in lower:
            return value
        if "万亿" in lower or "trillion" in lower:
            return value * _BILLIONS_PER_TRILLION
    if series_id is not None and series_id.upper() in _MILLION_SERIES_IDS:
        return value / _MILLIONS_PER_BILLION
    return value


def extract_fred_series(
    fred_frame: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str] = (),
) -> pl.DataFrame:
    """Extract one deduplicated ascending ``obs_date`` series from FRED."""
    if fred_frame.is_empty():
        return fred_frame.head(0)
    code_candidates = [series_id, *indicator_codes]
    filtered = fred_frame.filter(
        (pl.col("series_id") == series_id)
        | pl.col("indicator_code").is_in(code_candidates)
    ).filter(pl.col("obs_date").is_not_null() & pl.col("value").is_not_null())
    if filtered.is_empty():
        return filtered
    return (
        filtered.sort(["obs_date", "realtime_start"])
        .unique(subset=["obs_date"], keep="last")
        .sort("obs_date")
    )


def count_limit_list_on_date(
    limit_frame: pl.DataFrame,
    target_date: date | None,
) -> tuple[int, int, int]:
    """Return ``(limit_up, limit_down, broken_limit)`` counts for one date."""
    if limit_frame.is_empty() or target_date is None:
        return 0, 0, 0
    day_df = limit_frame.filter(pl.col("trade_date") == target_date)
    if day_df.is_empty():
        return 0, 0, 0
    up_cnt = 0
    down_cnt = 0
    broken_cnt = 0
    for raw_type in day_df.get_column("limit_type").drop_nulls().to_list():
        token = str(raw_type).strip().upper()
        if token in _LIMIT_UP_TOKENS:
            up_cnt += 1
        elif token in _LIMIT_DOWN_TOKENS:
            down_cnt += 1
        elif token in _LIMIT_BROKEN_TOKENS:
            broken_cnt += 1
    return up_cnt, down_cnt, broken_cnt


def latest_visible_date(frame: pl.DataFrame, date_col: str) -> date | None:
    """Return the maximum non-null ``date`` value in ``frame[date_col]``."""
    if frame.is_empty() or date_col not in frame.columns:
        return None
    non_null = frame.get_column(date_col).drop_nulls()
    if non_null.len() == 0:
        return None
    raw_max = non_null.max()
    return raw_max if isinstance(raw_max, date) else None


def query_recent_with_fallback(
    lake_query: LakeQueryService,
    dataset_key: str,
    *,
    clock: QueryClock,
    lookback_days: int = 31,
    instrument_ids: Sequence[int] | None = None,
    include_quarantined: bool = False,
) -> pl.DataFrame:
    """Query recent partitions first, falling back to full PIT-visible history."""
    recent_start = clock.as_of_date - timedelta(days=lookback_days)
    frame = lake_query.query(
        dataset_key,
        clock=clock,
        start_date=recent_start,
        instrument_ids=instrument_ids,
        include_quarantined=include_quarantined,
    )
    if not frame.is_empty():
        return frame
    return lake_query.query(
        dataset_key,
        clock=clock,
        instrument_ids=instrument_ids,
        include_quarantined=include_quarantined,
    )
