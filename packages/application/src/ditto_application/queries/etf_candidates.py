"""ETF exposure and comparable tool evidence from Lake + LakeCatalogStore."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import pairwise
from math import isfinite
from re import fullmatch
from statistics import median
from typing import NamedTuple

import polars as pl
from ditto_backtest.statistics.alpha import compute_total_return_tracking
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.etf_taxonomy import evaluate_etf_master_eligibility
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_frames import shift_date_clamped

__all__ = [
    "ETFCandidate",
    "ETFCandidateQuery",
    "ETFField",
    "ETFTracking",
    "TrackingLineage",
]

_FIELDS: tuple[str, ...] = (
    "list_status",
    "etf_type",
    "tracking_index",
    "asset_class",
    "fund_currency",
    "trading_currency",
    "aum",
    "management_fee",
    "custody_fee",
    "daily_amount",
    "trading_restriction",
    "distribution",
    "price_close",
    "lot_size",
    "tick_size",
    "settlement_cycle",
    "price_limit_pct",
    "commission_rate",
    "min_commission",
    "stamp_duty_rate",
    "transfer_fee_rate",
    "nav",
    "iopv",
)
_NUMERIC = frozenset(
    {
        "aum",
        "management_fee",
        "custody_fee",
        "daily_amount",
        "price_close",
        "lot_size",
        "tick_size",
        "settlement_cycle",
        "price_limit_pct",
        "commission_rate",
        "min_commission",
        "stamp_duty_rate",
        "transfer_fee_rate",
        "nav",
        "iopv",
    }
)
_LIQUIDITY_DAYS = 20
_TRACKING_RETURNS = 252
_ISO_DATE_LENGTH = 10
_OBSERVATION_REQUIRED_COLS = frozenset(
    {
        "instrument_id",
        "field",
        "value",
        "observed_on",
        "published_at",
        "source_snapshot_id",
    }
)
_VALID_SORT_FIELDS = frozenset(
    {
        "ticker",
        "aum",
        "management_fee",
        "custody_fee",
        "daily_amount",
        "tracking_error",
    }
)


@dataclass(frozen=True)
class ETFField:
    """One field with its visibility and missing-data evidence."""

    value: str | float | None
    unit: str | None
    observed_on: str | None
    published_at: str | None
    source: str | None
    source_snapshot_id: str | None
    eligibility: str | None
    missing_reason: str | None
    eligibility_reasons: tuple[str, ...] = ()
    sample_count: int | None = None
    effective_from: str | None = None
    effective_to: str | None = None


class TrackingLineage(NamedTuple):
    """Snapshot identities behind one tracking evaluation."""

    source_snapshot_id: str
    calendar_shards: tuple[tuple[str, str, str], ...]

    @property
    def calendar_snapshot_ids(self) -> tuple[str, ...]:
        """Every calendar shard identity in authoritative order."""
        return tuple(shard_id for shard_id, _first, _last in self.calendar_shards)


@dataclass(frozen=True)
class ETFTracking:
    """Aligned total-return comparison with explicit qualification status."""

    status: str
    reason: str | None
    tracking_deviation_rate: float | None = None
    tracking_error_rate: float | None = None
    sample_count: int = 0
    start: str | None = None
    end: str | None = None
    currency: str | None = None
    benchmark_id: str | None = None
    source_snapshot_id: str | None = None
    calendar_snapshot_ids: tuple[str, ...] = ()
    method: str = (
        "dividend-reinvested NAV total return vs same-currency index total return; "
        "formal results require the same UTC valuation time; "
        "252 aligned daily returns; sample std (ddof=1) * sqrt(252)"
    )


@dataclass(frozen=True)
class ETFCandidate:
    """A real ETF instrument and its comparable reference fields."""

    instrument_id: int
    ticker: str
    name: str
    exchange: str
    is_active: bool
    fields: dict[str, ETFField]
    tracking: ETFTracking | None = None


def _format_utc_z(value: datetime) -> str:
    """Format a UTC datetime with 4-digit year across Linux glibc and macOS."""
    return (
        f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
        f"T{value.hour:02d}:{value.minute:02d}:{value.second:02d}Z"
    )


def _validate_cutoff(value: str) -> datetime:
    """Require canonical UTC timestamps."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AppQueryError(
            "knowledge cutoff must be canonical UTC (YYYY-MM-DDTHH:MM:SSZ)"
        ) from exc
    offset = parsed.utcoffset()
    if _format_utc_z(parsed) != value or offset is None or offset.total_seconds() != 0:
        raise AppQueryError(
            "knowledge cutoff must be canonical UTC (YYYY-MM-DDTHH:MM:SSZ)"
        )
    return parsed


def _parse_utc_timestamp(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo is not None else None
    text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _iso_date(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw).strip()
    return text[:_ISO_DATE_LENGTH] if len(text) >= _ISO_DATE_LENGTH else None


def _non_negative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) and number >= 0 else None


def _positive_number(value: object) -> float | None:
    number = _non_negative_number(value)
    return number if number is not None and number > 0 else None


def _missing_field(reason: str = "no_observation") -> ETFField:
    return ETFField(
        value=None,
        unit=None,
        observed_on=None,
        published_at=None,
        source=None,
        source_snapshot_id=None,
        eligibility=None,
        missing_reason=reason,
    )


@dataclass(frozen=True)
class _FieldMeta:
    observed_on: str
    published_at: str
    source_snapshot_id: str
    source: str = "lake_v2_etf_rules"
    effective_from: str | None = None


def _display_field(
    value: str | float,
    *,
    unit: str,
    meta: _FieldMeta,
    sample_count: int | None = None,
) -> ETFField:
    return ETFField(
        value=value,
        unit=unit,
        observed_on=meta.observed_on,
        published_at=meta.published_at,
        source=meta.source,
        source_snapshot_id=meta.source_snapshot_id,
        eligibility="display_allowed",
        missing_reason=None,
        sample_count=sample_count,
        effective_from=meta.effective_from,
    )


def _load_reference_observations(
    lake_market: LakeMarketReader | None,
) -> pl.DataFrame | None:
    if lake_market is None:
        return None
    root = lake_market.catalog_store.state_root
    path = root / "fixture_meta" / "etf_reference.parquet"
    if not path.is_file():
        path = root.parent / "fixture_meta" / "etf_reference.parquet"
    if not path.is_file():
        return None
    try:
        frame = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError):
        return None
    if frame.is_empty() or not _OBSERVATION_REQUIRED_COLS.issubset(frame.columns):
        return None
    filtered = frame.filter(
        pl.col("instrument_id").is_not_null()
        & pl.col("field").is_not_null()
        & pl.col("observed_on").is_not_null()
        & pl.col("published_at").is_not_null()
        & pl.col("source_snapshot_id").is_not_null()
    )
    return filtered if not filtered.is_empty() else None


def _parse_row_date(raw: object) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if len(text) >= _ISO_DATE_LENGTH:
        try:
            return date.fromisoformat(text[:_ISO_DATE_LENGTH])
        except ValueError:
            return None
    return None


def _row_eligible_on(row: dict[str, object], asof_iso: str) -> bool:
    code = str(
        row.get("vendor_code") or row.get("source_ticker") or row.get("ticker") or ""
    )
    target_d = date.fromisoformat(asof_iso)
    eligibility = evaluate_etf_master_eligibility(
        ticker=code,
        name=str(row.get("name") or ""),
        asset_class=str(row.get("asset_class") or "etf"),
        exchange=str(row.get("exchange")) if row.get("exchange") else None,
        etf_category=str(row.get("etf_category")) if row.get("etf_category") else None,
        list_date=_parse_row_date(row.get("list_date")),
        delist_date=_parse_row_date(row.get("delist_date")),
        target_date=target_d,
    )
    return eligibility.eligible


def _row_active_on(row: dict[str, object], asof_iso: str) -> bool:
    list_date_raw = row.get("list_date")
    delist_date_raw = row.get("delist_date")
    if list_date_raw is not None and str(list_date_raw)[:10] > asof_iso:
        return False
    return not (delist_date_raw is not None and str(delist_date_raw)[:10] <= asof_iso)


def _row_matches_search(row: dict[str, object], search: str | None) -> bool:
    if not search:
        return True
    ticker = str(row["ticker"])
    name = str(row.get("name") or "")
    return search.casefold() in f"{ticker} {name}".casefold()


def _row_matches_filters(
    row: dict[str, object],
    *,
    asof_iso: str,
    exposure: str | None,
    asset_exposure: str | None,
    search: str | None,
) -> bool:
    if not _row_eligible_on(row, asof_iso) or not _row_matches_search(row, search):
        return False
    category = str(row.get("etf_category") or "")
    if not category:
        return False
    if asset_exposure and category != asset_exposure:
        return False
    return not (exposure and category != exposure)


def _field_from_observations(
    rows: list[dict[str, object]],
    *,
    numeric: bool,
) -> ETFField:
    if not rows:
        return _missing_field("no_observation")
    row = rows[0]
    raw_value = row.get("value")
    parsed_value: str | float | None = (
        _non_negative_number(raw_value)
        if numeric
        else (str(raw_value) if raw_value is not None else None)
    )
    if parsed_value is None:
        return _missing_field("invalid_numeric_observation")
    source = str(row.get("source") or "recorded")
    snapshot_id = str(row["source_snapshot_id"])
    recorded = source == "recorded" and snapshot_id.startswith("snapshot:recorded:")
    pub_dt = _parse_utc_timestamp(row.get("published_at"))
    published_at = (
        _format_utc_z(pub_dt) if pub_dt is not None else str(row["published_at"])
    )
    eff_from = _iso_date(row.get("effective_from")) or _iso_date(row.get("observed_on"))
    eff_to = _iso_date(row.get("effective_to"))
    return ETFField(
        value=parsed_value,
        unit=str(row.get("unit") or "text"),
        observed_on=_iso_date(row.get("observed_on")),
        published_at=published_at,
        source=source,
        source_snapshot_id=snapshot_id,
        eligibility="unverified" if recorded else "display_allowed",
        missing_reason=None,
        eligibility_reasons=("RECORDED_REFERENCE_ONLY",) if recorded else (),
        effective_from=eff_from,
        effective_to=eff_to,
    )


def _liquidity_from_observations(
    rows: list[dict[str, object]],
    sessions: list[str],
) -> ETFField:
    if not rows:
        return _missing_field("no_observation")
    by_date: dict[str, dict[str, object]] = {}
    for row in rows:
        day = _iso_date(row.get("observed_on"))
        if day is not None:
            by_date.setdefault(day, row)
    sample = [by_date[day] for day in sessions if day in by_date]
    if len(sessions) != _LIQUIDITY_DAYS or len(sample) != _LIQUIDITY_DAYS:
        return ETFField(
            value=None,
            unit=None,
            observed_on=None,
            published_at=None,
            source=None,
            source_snapshot_id=None,
            eligibility=None,
            missing_reason="incomplete_20_session_window",
            sample_count=len(sample),
        )
    values = [_non_negative_number(item.get("value")) for item in sample]
    if any(val is None for val in values):
        return ETFField(
            value=None,
            unit=None,
            observed_on=None,
            published_at=None,
            source=None,
            source_snapshot_id=None,
            eligibility=None,
            missing_reason="invalid_amount_observation",
            sample_count=sum(val is not None for val in values),
        )
    latest = sample[-1]
    source = str(latest.get("source") or "recorded")
    snapshot_id = str(latest["source_snapshot_id"])
    recorded = source == "recorded" and snapshot_id.startswith("snapshot:recorded:")
    pub_dt = _parse_utc_timestamp(latest.get("published_at"))
    published_at = (
        _format_utc_z(pub_dt) if pub_dt is not None else str(latest["published_at"])
    )
    return ETFField(
        value=float(median(val for val in values if val is not None)),
        unit=str(latest.get("unit") or "CNY"),
        observed_on=_iso_date(latest.get("observed_on")),
        published_at=published_at,
        source=source,
        source_snapshot_id=snapshot_id,
        eligibility="unverified" if recorded else "display_allowed",
        missing_reason=None,
        eligibility_reasons=("RECORDED_REFERENCE_ONLY",) if recorded else (),
        sample_count=_LIQUIDITY_DAYS,
    )


def _tracking_units(
    fund_rows: list[dict[str, object]],
    benchmark_rows: list[dict[str, object]],
    benchmark_id: str,
    *,
    formal: bool,
) -> tuple[str | None, str | None]:
    currencies = {
        str(row.get("unit") or "").split(":", 1)[0]
        for row in (*fund_rows, *benchmark_rows)
    }
    if len(currencies) != 1 or not next(iter(currencies)):
        return None, "currency_or_benchmark_mismatch"
    currency = next(iter(currencies))
    fund_prefix = f"{currency}:nav_total_return"
    benchmark_prefix = f"{currency}:index_total_return:{benchmark_id}"
    fund_units = {str(row.get("unit") or "") for row in fund_rows}
    benchmark_units = {str(row.get("unit") or "") for row in benchmark_rows}
    if any(not u.startswith(fund_prefix) for u in fund_units) or any(
        not u.startswith(benchmark_prefix) for u in benchmark_units
    ):
        return None, "currency_or_benchmark_mismatch"
    fund_vals = {u.removeprefix(fund_prefix) for u in fund_units}
    bench_vals = {u.removeprefix(benchmark_prefix) for u in benchmark_units}
    if len(fund_vals) != 1 or fund_vals != bench_vals:
        return None, "valuation_time_not_aligned"
    valuation = next(iter(fund_vals))
    if (formal or valuation) and not fullmatch(
        r":valuation=([01][0-9]|2[0-3]):[0-5][0-9]Z", valuation
    ):
        return None, "valuation_time_not_aligned"
    return currency, None


_CALENDAR_SNAPSHOT_IDS: tuple[str, ...] = ("lake:trading_calendar:SSE",)


def _unavailable_tracking(
    reason: str,
    *,
    source_snapshot_id: str,
    sample_count: int = 0,
    start: str | None = None,
    end: str | None = None,
    currency: str | None = None,
    benchmark_id: str | None = None,
) -> ETFTracking:
    return ETFTracking(
        status="unavailable",
        reason=reason,
        sample_count=sample_count,
        start=start,
        end=end,
        currency=currency,
        benchmark_id=benchmark_id,
        source_snapshot_id=source_snapshot_id,
        calendar_snapshot_ids=_CALENDAR_SNAPSHOT_IDS,
    )


def _align_tracking_rows(
    inst_rows: dict[str, list[dict[str, object]]],
    sessions: list[str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]] | tuple[str, int]:
    fund: dict[str, dict[str, object]] = {}
    for row in inst_rows.get("nav_total_return", []):
        day = _iso_date(row.get("observed_on"))
        if day is not None:
            fund.setdefault(day, row)
    benchmark: dict[str, dict[str, object]] = {}
    for row in inst_rows.get("benchmark_total_return", []):
        day = _iso_date(row.get("observed_on"))
        if day is not None:
            benchmark.setdefault(day, row)
    common = [day in fund and day in benchmark for day in sessions]
    if all(common):
        return [fund[day] for day in sessions], [benchmark[day] for day in sessions]
    missing_fund = any(day not in fund for day in sessions)
    missing_bench = any(day not in benchmark for day in sessions)
    if missing_fund and missing_bench:
        reason = "fund_and_benchmark_total_return_missing"
    elif missing_fund:
        reason = "fund_nav_total_return_missing"
    else:
        reason = "benchmark_total_return_missing"
    return reason, sum(left and right for left, right in pairwise(common))


def _evaluate_recorded_levels(
    fund_rows: list[dict[str, object]],
    bench_rows: list[dict[str, object]],
    *,
    benchmark_id: str,
    sessions: list[str],
    source_snapshot_id: str,
) -> ETFTracking:
    currency, unit_reason = _tracking_units(
        fund_rows, bench_rows, benchmark_id, formal=False
    )
    if unit_reason is not None:
        return _unavailable_tracking(
            unit_reason,
            source_snapshot_id=source_snapshot_id,
            sample_count=_TRACKING_RETURNS,
            start=sessions[1],
            end=sessions[-1],
            benchmark_id=benchmark_id,
        )
    fund_levels = [
        val for row in fund_rows if (val := _positive_number(row.get("value")))
    ]
    bench_levels = [
        val for row in bench_rows if (val := _positive_number(row.get("value")))
    ]
    if len(fund_levels) != len(fund_rows) or len(bench_levels) != len(bench_rows):
        return _unavailable_tracking(
            "invalid_total_return_level",
            source_snapshot_id=source_snapshot_id,
            sample_count=_TRACKING_RETURNS,
            start=sessions[1],
            end=sessions[-1],
            currency=currency,
            benchmark_id=benchmark_id,
        )
    try:
        deviation, error = compute_total_return_tracking(fund_levels, bench_levels)
    except ValueError:
        return _unavailable_tracking(
            "invalid_total_return_level",
            source_snapshot_id=source_snapshot_id,
            sample_count=_TRACKING_RETURNS,
            start=sessions[1],
            end=sessions[-1],
            currency=currency,
            benchmark_id=benchmark_id,
        )
    return ETFTracking(
        status="reference_only",
        reason="RECORDED_REFERENCE_ONLY",
        tracking_deviation_rate=deviation,
        tracking_error_rate=error,
        sample_count=_TRACKING_RETURNS,
        start=sessions[1],
        end=sessions[-1],
        currency=currency,
        benchmark_id=benchmark_id,
        source_snapshot_id=source_snapshot_id,
        calendar_snapshot_ids=_CALENDAR_SNAPSHOT_IDS,
    )


def _compute_recorded_tracking(
    inst_rows: dict[str, list[dict[str, object]]],
    sessions: list[str],
    relation: ETFField,
    *,
    source_snapshot_id: str,
) -> ETFTracking:
    if not isinstance(relation.value, str):
        return _unavailable_tracking(
            "tracking_index_unavailable", source_snapshot_id=source_snapshot_id
        )
    early_reason = (
        "insufficient_trading_sessions"
        if len(sessions) != _TRACKING_RETURNS + 1
        else "tracking_relation_changed"
        if relation.effective_from is None or relation.effective_from > sessions[0]
        else None
    )
    if early_reason is not None:
        return _unavailable_tracking(
            early_reason, source_snapshot_id=source_snapshot_id
        )
    first, second = _align_tracking_rows(inst_rows, sessions)
    if isinstance(first, str):
        return _unavailable_tracking(
            first,
            source_snapshot_id=source_snapshot_id,
            sample_count=second if isinstance(second, int) else 0,
            start=sessions[1],
            end=sessions[-1],
            benchmark_id=relation.value,
        )
    if not isinstance(second, list):
        return _unavailable_tracking(
            "fund_and_benchmark_total_return_missing",
            source_snapshot_id=source_snapshot_id,
        )
    fund_rows, bench_rows = first, second
    series_sources = (
        relation.source,
        *(str(r.get("source") or "recorded") for r in (*fund_rows, *bench_rows)),
    )
    if not (
        source_snapshot_id.startswith("snapshot:recorded:")
        and all(src == "recorded" for src in series_sources)
    ):
        return _unavailable_tracking(
            "formal_data_unready",
            source_snapshot_id=source_snapshot_id,
            sample_count=_TRACKING_RETURNS,
            start=sessions[1],
            end=sessions[-1],
            benchmark_id=relation.value,
        )
    return _evaluate_recorded_levels(
        fund_rows,
        bench_rows,
        benchmark_id=relation.value,
        sessions=sessions,
        source_snapshot_id=source_snapshot_id,
    )


@dataclass(frozen=True, slots=True)
class _ObservationQuery:
    decision_day: date
    parsed_cutoff: datetime
    source_snapshot_id: str
    exposure: str | None
    asset_exposure: str | None
    search: str | None
    sort_field: str


def _group_visible_observations(
    snap_df: pl.DataFrame,
    *,
    asof_iso: str,
    parsed_cutoff: datetime,
) -> dict[int, dict[str, list[dict[str, object]]]]:
    published_visible = [
        row
        for row in snap_df.to_dicts()
        if (pub_dt := _parse_utc_timestamp(row.get("published_at"))) is not None
        and pub_dt <= parsed_cutoff
    ]
    if not published_visible:
        raise AppQueryError("source snapshot is future at cutoff")
    by_instrument: dict[int, dict[str, list[dict[str, object]]]] = {}
    allowed_fields = frozenset(_FIELDS) | {
        "nav_total_return",
        "benchmark_total_return",
    }
    for row in published_visible:
        obs_day = _iso_date(row.get("observed_on"))
        if obs_day is None or obs_day > asof_iso:
            continue
        eff_from = _iso_date(row.get("effective_from")) or obs_day
        eff_to = _iso_date(row.get("effective_to"))
        if eff_from > asof_iso or (eff_to is not None and asof_iso >= eff_to):
            continue
        field_name = str(row["field"])
        if field_name in allowed_fields:
            iid = int(str(row["instrument_id"]))
            by_instrument.setdefault(iid, {}).setdefault(field_name, []).append(row)
    for field_map in by_instrument.values():
        for rows in field_map.values():
            rows.sort(
                key=lambda r: (
                    _iso_date(r.get("observed_on")) or "",
                    _iso_date(r.get("effective_from")) or "",
                    str(r.get("published_at") or ""),
                ),
                reverse=True,
            )
    return by_instrument


class ETFCandidateQuery:
    """Read-only ETF candidate projection via MetadataService + LakeMarketReader."""

    def __init__(
        self,
        metadata: MetadataService,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._metadata = metadata
        self._lake_market = lake_market

    def snapshots(self, *, cutoff: str) -> list[str]:
        """List ETF reference generation identities visible at ``cutoff``."""
        parsed_cutoff = _validate_cutoff(cutoff)
        recorded: list[tuple[datetime, str]] = []
        obs_df = _load_reference_observations(self._lake_market)
        if obs_df is not None:
            latest_by_snap: dict[str, datetime] = {}
            earliest_by_snap: dict[str, datetime] = {}
            for row in obs_df.select("source_snapshot_id", "published_at").iter_rows(
                named=True
            ):
                snap_id = str(row["source_snapshot_id"])
                pub_dt = _parse_utc_timestamp(row["published_at"])
                if pub_dt is None:
                    continue
                prev_min = earliest_by_snap.get(snap_id)
                if prev_min is None or pub_dt < prev_min:
                    earliest_by_snap[snap_id] = pub_dt
                prev_max = latest_by_snap.get(snap_id)
                if prev_max is None or pub_dt > prev_max:
                    latest_by_snap[snap_id] = pub_dt
            for snap_id, min_pub in earliest_by_snap.items():
                if min_pub <= parsed_cutoff:
                    recorded.append((latest_by_snap[snap_id], snap_id))
            recorded.sort(key=lambda item: (item[0], item[1]), reverse=True)
        recorded_ids = [snap_id for _ts, snap_id in recorded]

        if self._lake_market is not None:
            wm = self._lake_market.catalog_store.get_watermark("etf_bar_daily")
            lake_ids: list[str] = []
            if wm is not None and wm.lake_generation_id > 0:
                floor = max(0, wm.lake_generation_id - 20)
                lake_ids = [
                    f"lake:etf_bar_daily:gen-{gen}"
                    for gen in range(wm.lake_generation_id, floor, -1)
                ]
            return list(dict.fromkeys([*recorded_ids, *lake_ids]))
        entries = self._metadata.instrument.list_etf_reference_snapshots()
        fallback_ids = [
            str(item["snapshot_id"]) for item in entries if item.get("snapshot_id")
        ]
        return list(dict.fromkeys([*recorded_ids, *fallback_ids]))

    def list_candidates(
        self,
        *,
        asof: str,
        cutoff: str,
        source_snapshot_id: str,
        exposure: str | None = None,
        asset_exposure: str | None = None,
        search: str | None = None,
        sort_field: str = "ticker",
    ) -> list[ETFCandidate]:
        """Project comparable ETF candidates from Tier 2 master + Tier 1 Lake."""
        decision_day = date.fromisoformat(asof)
        parsed_cutoff = _validate_cutoff(cutoff)
        if parsed_cutoff.date() < decision_day:
            raise AppQueryError("knowledge cutoff must not precede as-of date")
        if not source_snapshot_id:
            raise AppQueryError("source snapshot is required")
        if sort_field not in _VALID_SORT_FIELDS:
            raise AppQueryError("unsupported ETF sort field")

        ref_df = self._metadata.instrument.find_etf_reference()
        if ref_df.is_empty():
            return []

        obs_df = _load_reference_observations(self._lake_market)
        if obs_df is not None:
            snap_df = obs_df.filter(
                pl.col("source_snapshot_id").cast(pl.String) == source_snapshot_id
            )
            if not snap_df.is_empty():
                return self._list_candidates_from_observations(
                    ref_df=ref_df,
                    snap_df=snap_df,
                    query=_ObservationQuery(
                        decision_day=decision_day,
                        parsed_cutoff=parsed_cutoff,
                        source_snapshot_id=source_snapshot_id,
                        exposure=exposure,
                        asset_exposure=asset_exposure,
                        search=search,
                        sort_field=sort_field,
                    ),
                )

        try:
            cutoff_clock = clock_from_cutoff(parsed_cutoff)
        except ValueError as exc:
            raise AppQueryError(str(exc)) from exc
        effective_clock = (
            cutoff_clock
            if cutoff_clock.as_of_date <= decision_day
            else QueryClock.post_close(decision_day)
        )

        bars_by_id = self._load_recent_etf_bars(decision_day, effective_clock)
        navs_by_id = self._load_recent_etf_navs(decision_day, effective_clock)
        candidates: list[ETFCandidate] = []
        asof_iso = decision_day.isoformat()
        for row in ref_df.to_dicts():
            if not _row_matches_filters(
                row,
                asof_iso=asof_iso,
                exposure=exposure,
                asset_exposure=asset_exposure,
                search=search,
            ):
                continue

            iid = int(row["instrument_id"])
            fields = self._build_fields(
                row=row,
                bars=bars_by_id.get(iid, []),
                navs=navs_by_id.get(iid, []),
                asof_iso=asof_iso,
                cutoff=cutoff,
                source_snapshot_id=source_snapshot_id,
            )
            candidates.append(
                ETFCandidate(
                    instrument_id=iid,
                    ticker=str(row["ticker"]),
                    name=str(row.get("name") or ""),
                    exchange=str(row["exchange"]),
                    is_active=bool(row.get("is_active", True)),
                    fields=fields,
                    tracking=ETFTracking(
                        status="unavailable",
                        reason="benchmark_total_return_series_not_materialized",
                        source_snapshot_id=source_snapshot_id,
                        calendar_snapshot_ids=("lake:trading_calendar:SSE",),
                    ),
                )
            )
        return _sort_candidates(candidates, sort_field)

    def _list_candidates_from_observations(
        self,
        *,
        ref_df: pl.DataFrame,
        snap_df: pl.DataFrame,
        query: _ObservationQuery,
    ) -> list[ETFCandidate]:
        asof_iso = query.decision_day.isoformat()
        by_instrument = _group_visible_observations(
            snap_df, asof_iso=asof_iso, parsed_cutoff=query.parsed_cutoff
        )
        open_days = (
            [
                d.isoformat()
                for d in self._lake_market.open_trading_dates(
                    shift_date_clamped(query.decision_day, -550), query.decision_day
                )
            ]
            if self._lake_market is not None
            else []
        )
        tracking_sessions = open_days[-(_TRACKING_RETURNS + 1) :]
        liquidity_start = shift_date_clamped(query.decision_day, -60).isoformat()
        liquidity_sessions = [d for d in open_days if d >= liquidity_start][
            -_LIQUIDITY_DAYS:
        ]

        candidates: list[ETFCandidate] = []
        for row in ref_df.to_dicts():
            if not _row_eligible_on(row, asof_iso) or not _row_matches_search(
                row, query.search
            ):
                continue
            iid = int(row["instrument_id"])
            inst_rows = by_instrument.get(iid, {})
            fields: dict[str, ETFField] = {
                name: _field_from_observations(
                    inst_rows.get(name, []), numeric=name in _NUMERIC
                )
                for name in _FIELDS
                if name != "daily_amount"
            }
            fields["daily_amount"] = _liquidity_from_observations(
                inst_rows.get("daily_amount", []), liquidity_sessions
            )
            if query.exposure and fields["tracking_index"].value != query.exposure:
                continue
            if (
                query.asset_exposure
                and fields["asset_class"].value != query.asset_exposure
            ):
                continue
            list_status_val = fields["list_status"].value
            is_active = (
                list_status_val == "L"
                if list_status_val is not None
                else bool(row.get("is_active", True))
            )
            candidates.append(
                ETFCandidate(
                    instrument_id=iid,
                    ticker=str(row["ticker"]),
                    name=str(row.get("name") or ""),
                    exchange=str(row["exchange"]),
                    is_active=is_active,
                    fields=fields,
                    tracking=_compute_recorded_tracking(
                        inst_rows,
                        tracking_sessions,
                        fields["tracking_index"],
                        source_snapshot_id=query.source_snapshot_id,
                    ),
                )
            )
        return _sort_candidates(candidates, query.sort_field)

    def _load_recent_etf_bars(
        self,
        decision_day: date,
        clock: QueryClock,
    ) -> dict[int, list[dict[str, object]]]:
        if self._lake_market is None:
            return {}
        bars = self._lake_market.bars(
            asset_class="etf",
            clock=clock,
            start=shift_date_clamped(decision_day, -60),
            end=decision_day,
            adj=AdjType.NONE,
        )
        if bars.is_empty():
            return {}
        grouped: dict[int, list[dict[str, object]]] = {}
        for row in bars.sort(["instrument_id", "trade_date"]).iter_rows(named=True):
            grouped.setdefault(int(row["instrument_id"]), []).append(row)
        return grouped

    def _load_recent_etf_navs(
        self,
        decision_day: date,
        clock: QueryClock,
    ) -> dict[int, list[dict[str, object]]]:
        if self._lake_market is None:
            return {}
        navs = self._lake_market.query_dataset(
            "etf_nav_daily",
            clock=clock,
            start=shift_date_clamped(decision_day, -60),
            end=decision_day,
        )
        if navs.is_empty():
            return {}
        grouped: dict[int, list[dict[str, object]]] = {}
        for row in navs.sort(["instrument_id", "trade_date"]).iter_rows(named=True):
            grouped.setdefault(int(row["instrument_id"]), []).append(row)
        return grouped

    @staticmethod
    def _build_fields(
        *,
        row: dict[str, object],
        bars: list[dict[str, object]],
        navs: list[dict[str, object]] | None = None,
        asof_iso: str,
        cutoff: str,
        source_snapshot_id: str,
    ) -> dict[str, ETFField]:
        fields: dict[str, ETFField] = {name: _missing_field() for name in _FIELDS}
        list_date = str(row["list_date"])[:10] if row.get("list_date") else None
        is_active = bool(row.get("is_active", True))
        category = str(row.get("etf_category") or "broad_equity")
        rule_meta = _FieldMeta(
            observed_on=asof_iso,
            published_at=cutoff,
            source_snapshot_id=source_snapshot_id,
            effective_from=list_date,
        )

        fields["list_status"] = _display_field(
            "L" if is_active else "D", unit="text", meta=rule_meta
        )
        fields["etf_type"] = _display_field(category, unit="text", meta=rule_meta)
        fields["asset_class"] = _display_field(category, unit="text", meta=rule_meta)
        fields["fund_currency"] = _display_field("CNY", unit="text", meta=rule_meta)
        fields["trading_currency"] = _display_field("CNY", unit="text", meta=rule_meta)
        fields["lot_size"] = _display_field(100.0, unit="count", meta=rule_meta)
        fields["tick_size"] = _display_field(0.001, unit="price", meta=rule_meta)
        fields["trading_restriction"] = _display_field(
            "none", unit="text", meta=rule_meta
        )
        if row.get("settlement_cycle") is not None:
            fields["settlement_cycle"] = _display_field(
                float(str(row["settlement_cycle"])), unit="days", meta=rule_meta
            )
        if row.get("limit_pct") is not None:
            fields["price_limit_pct"] = _display_field(
                float(str(row["limit_pct"])), unit="ratio", meta=rule_meta
            )

        if bars:
            latest = bars[-1]
            latest_day = str(latest["trade_date"])[:10]
            latest_meta = _FieldMeta(
                observed_on=latest_day,
                published_at=cutoff,
                source="etf_daily",
                source_snapshot_id=source_snapshot_id,
            )
            if latest.get("close") is not None:
                fields["price_close"] = _display_field(
                    float(str(latest["close"])), unit="cny", meta=latest_meta
                )
            nav_source = navs if navs else bars
            nav_rows = [b for b in nav_source if b.get("unit_nav") is not None]
            if nav_rows:
                nav_latest = nav_rows[-1]
                nav_meta = _FieldMeta(
                    observed_on=str(nav_latest["trade_date"])[:10],
                    published_at=cutoff,
                    source="etf_nav_daily" if navs else "etf_bar_daily",
                    source_snapshot_id=source_snapshot_id,
                )
                fields["nav"] = _display_field(
                    float(str(nav_latest["unit_nav"])), unit="cny", meta=nav_meta
                )
            share_rows = [
                b
                for b in nav_source
                if b.get("fund_shares") is not None and b.get("unit_nav") is not None
            ]
            if share_rows:
                aum_row = share_rows[-1]
                aum_val = float(str(aum_row["fund_shares"])) * float(
                    str(aum_row["unit_nav"])
                )
                aum_meta = _FieldMeta(
                    observed_on=str(aum_row["trade_date"])[:10],
                    published_at=cutoff,
                    source="etf_nav_daily" if navs else "etf_bar_daily",
                    source_snapshot_id=source_snapshot_id,
                )
                fields["aum"] = _display_field(aum_val, unit="cny", meta=aum_meta)
            amounts = [
                float(str(b["amount"]))
                for b in bars[-_LIQUIDITY_DAYS:]
                if b.get("amount") is not None
            ]
            if len(amounts) == _LIQUIDITY_DAYS:
                fields["daily_amount"] = _display_field(
                    float(median(amounts)),
                    unit="cny",
                    meta=latest_meta,
                    sample_count=_LIQUIDITY_DAYS,
                )
            else:
                fields["daily_amount"] = ETFField(
                    value=None,
                    unit=None,
                    observed_on=None,
                    published_at=None,
                    source=None,
                    source_snapshot_id=None,
                    eligibility=None,
                    missing_reason="incomplete_20_session_window",
                    sample_count=len(amounts),
                )
        return fields


def _sort_candidates(
    candidates: list[ETFCandidate], sort_field: str
) -> list[ETFCandidate]:
    if sort_field == "ticker":
        return sorted(candidates, key=lambda item: item.ticker)
    if sort_field == "tracking_error":
        return sorted(
            candidates,
            key=lambda item: (
                item.tracking is None or item.tracking.tracking_error_rate is None,
                item.tracking.tracking_error_rate
                if item.tracking and item.tracking.tracking_error_rate is not None
                else 0.0,
                item.ticker,
            ),
        )
    reverse = sort_field in {"aum", "daily_amount"}
    with_value = [
        item
        for item in candidates
        if isinstance(item.fields[sort_field].value, (int, float))
    ]
    without_value = [
        item
        for item in candidates
        if not isinstance(item.fields[sort_field].value, (int, float))
    ]
    with_value.sort(
        key=lambda item: (
            float(item.fields[sort_field].value or 0.0) * (-1.0 if reverse else 1.0),
            item.ticker,
        )
    )
    without_value.sort(key=lambda item: item.ticker)
    return with_value + without_value
