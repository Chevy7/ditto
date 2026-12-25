"""Shared PIT-safe Tier 1 Lake, ReferenceStore, and LakeCatalogStore query helpers."""

from __future__ import annotations

import math
from collections.abc import Sequence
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
    "get_instrument_master",
    "latest_visible_date",
    "list_visible_instrument_dq_anomalies",
    "load_instrument_master",
    "query_recent_with_fallback",
    "resolve_default_clock",
    "resolve_latest_watermark_clock",
    "safe_float",
    "safe_int",
    "shift_date_clamped",
    "subtract_years",
]

_OPEN_DQ_DISPOSITIONS: Final[frozenset[str]] = frozenset({"open", "quarantined"})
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
