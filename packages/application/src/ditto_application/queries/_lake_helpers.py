"""Shared PIT-safe Tier 1 Lake, ReferenceStore, and LakeCatalogStore query helpers."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyRow,
    DQDisposition,
    DQSeverity,
    LakeCatalogStore,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

__all__ = [
    "count_limit_list_on_date",
    "extract_fred_series",
    "get_instrument_master",
    "latest_visible_date",
    "latest_visible_etf_nav",
    "list_visible_instrument_dq_anomalies",
    "load_instrument_master",
    "normalize_usd_billions",
    "normalize_yield_decimal",
    "query_recent_with_fallback",
    "resolve_default_clock",
    "resolve_lagged_etf_premium",
    "resolve_latest_watermark_clock",
    "safe_float",
    "safe_int",
    "shift_date_clamped",
    "subtract_years",
]

_OPEN_DQ_DISPOSITIONS: Final[frozenset[str]] = frozenset({"open", "quarantined"})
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


def shift_date_clamped(day: date, days: int) -> date:
    """Shift ``day`` by ``days``, clamping within ``[date.min, date.max]``."""
    if days < 0 and (day - date.min).days <= -days:
        return date.min
    if days > 0 and (date.max - day).days <= days:
        return date.max
    return day + timedelta(days=days)


def subtract_years(day: date, years: int) -> date:
    """Subtract calendar ``years`` from ``day``, clamped to ``[date.min, date.max]``."""
    target_year = day.year - years
    if target_year < date.min.year:
        return date.min
    if target_year > date.max.year:
        return date.max
    if day.month == _LEAP_MONTH and day.day == _LEAP_DAY:
        try:
            return date(target_year, _LEAP_MONTH, _LEAP_DAY)
        except ValueError:
            return date(target_year, _LEAP_MONTH, _LEAP_DAY - 1)
    return date(target_year, day.month, day.day)


def resolve_default_clock(
    catalog_store: LakeCatalogStore,
    dataset_keys: Sequence[str],
    *,
    clock: QueryClock | None,
) -> QueryClock | None:
    """Return explicit ``clock`` or first available watermark date at ``POST_CLOSE``."""
    if clock is not None:
        return clock
    for key in dataset_keys:
        wm = catalog_store.get_watermark(key)
        if wm is not None and wm.latest_business_date is not None:
            return QueryClock.post_close(wm.latest_business_date)
    return None


def resolve_latest_watermark_clock(
    catalog_store: LakeCatalogStore,
    dataset_keys: Sequence[str],
    *,
    clock: QueryClock | None,
) -> QueryClock | None:
    """Return explicit ``clock`` or max watermark date across ``dataset_keys``."""
    if clock is not None:
        return clock
    latest_dates: list[date] = []
    for key in dataset_keys:
        wm = catalog_store.get_watermark(key)
        if wm is not None and wm.latest_business_date is not None:
            latest_dates.append(wm.latest_business_date)
    if not latest_dates:
        return None
    return QueryClock.post_close(max(latest_dates))


def _coerce_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _coerce_dq_severity(raw: object) -> DQSeverity:
    value = str(raw)
    if value == "L1_REJECT_WRITE":
        return "L1_REJECT_WRITE"
    if value == "L2_QUARANTINE_ROW":
        return "L2_QUARANTINE_ROW"
    return "L3_DEGRADE_WITH_BADGE"


def _coerce_dq_disposition(raw: object) -> DQDisposition:
    value = str(raw)
    if value == "quarantined":
        return "quarantined"
    if value == "resolved":
        return "resolved"
    if value == "ignored":
        return "ignored"
    return "open"


def get_instrument_master(
    reference_store: ReferenceReaderPort,
    instrument_id: int,
) -> InstrumentMasterRow | None:
    """Read one ``instrument_master`` row via ``ReferenceReaderPort``."""
    return reference_store.get_instrument(instrument_id)


def load_instrument_master(
    reference_store: ReferenceReaderPort,
    *,
    instrument_ids: Sequence[int] | None = None,
    asset_class: str | None = None,
    is_active: bool | None = None,
) -> list[InstrumentMasterRow]:
    """Load ``instrument_master`` rows via ``ReferenceReaderPort``."""
    return reference_store.list_instruments(
        asset_class=asset_class,
        is_active=is_active,
        instrument_ids=instrument_ids,
    )


def list_visible_instrument_dq_anomalies(
    catalog_store: LakeCatalogStore,
    instrument_id: int,
    *,
    clock: QueryClock,
    dispositions: frozenset[str] = _OPEN_DQ_DISPOSITIONS,
    limit: int = 200,
) -> list[DQAnomalyRow]:
    """List PIT-visible DQ anomalies for one instrument under ``QueryClock``."""
    collected: dict[int, DQAnomalyRow] = {}
    for disp in sorted(dispositions):
        raw_rows = catalog_store.list_instrument_dq_anomalies(
            instrument_id,
            disposition=disp,
            limit=limit,
        )
        for raw in raw_rows:
            td = _coerce_optional_date(raw.get("trade_date"))
            if td is None:
                continue
            if clock.phase == POST_CLOSE:
                if td > clock.as_of_date:
                    continue
            elif td >= clock.as_of_date:
                continue
            raw_anomaly_id = safe_int(raw.get("anomaly_id"))
            if raw_anomaly_id is None:
                continue
            raw_iid = safe_int(raw.get("instrument_id"))
            collected[raw_anomaly_id] = DQAnomalyRow(
                anomaly_id=raw_anomaly_id,
                dataset_key=str(raw.get("dataset_key") or ""),
                trade_date=td,
                instrument_id=raw_iid,
                severity=_coerce_dq_severity(raw.get("severity")),
                rule_code=str(raw.get("rule_code") or ""),
                reason=str(raw.get("reason") or ""),
                disposition=_coerce_dq_disposition(raw.get("disposition")),
                detected_at=str(raw.get("detected_at") or ""),
                resolved_at=(
                    str(raw["resolved_at"])
                    if raw.get("resolved_at") is not None
                    else None
                ),
            )
    return sorted(
        collected.values(),
        key=lambda row: (row.detected_at, row.anomaly_id),
        reverse=True,
    )


def latest_visible_etf_nav(
    history: Sequence[Mapping[str, object]],
    *,
    clock: QueryClock | None = None,
) -> tuple[date | None, float | None]:
    """Reverse-scan ETF NAV/bar rows for latest visible ``(nav_date, nav)``."""
    for row in reversed(history):
        nav_d = row.get("nav_as_of_date") or row.get("trade_date")
        unit_nav = safe_float(row.get("unit_nav"))
        if clock is not None:
            avail_d = row.get("available_date")
            nav_avail = row.get("nav_available_date")
            if isinstance(avail_d, date) and avail_d > clock.as_of_date:
                continue
            if (
                avail_d is None
                and isinstance(nav_avail, date)
                and nav_avail >= clock.as_of_date
            ):
                continue
        if isinstance(nav_d, date) and unit_nav is not None and unit_nav > 0.0:
            return nav_d, unit_nav
    return None, None


def resolve_lagged_etf_premium(
    history: Sequence[Mapping[str, object]],
    *,
    latest_close: float | None,
    latest_trade_date: date | None,
    existing_lagged_premium: float | None,
    clock: QueryClock | None = None,
) -> tuple[date | None, float | None]:
    """Resolve ``(nav_as_of_date, lagged_premium_rate)`` from PIT-visible ETF bars."""
    nav_as_of, latest_unit_nav = latest_visible_etf_nav(history, clock=clock)
    lagged_prem = existing_lagged_premium
    if (
        lagged_prem is None
        and latest_close is not None
        and latest_unit_nav is not None
        and latest_unit_nav > 0.0
        and nav_as_of is not None
        and latest_trade_date is not None
        and nav_as_of < latest_trade_date
    ):
        lagged_prem = (latest_close - latest_unit_nav) / latest_unit_nav
    return nav_as_of, lagged_prem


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
    recent_start = shift_date_clamped(clock.as_of_date, -lookback_days)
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
