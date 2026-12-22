"""Application-layer trading-calendar & watermark catch-up checks for 4-wave jobs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation.storage.workstation_backup import (
    latest_workstation_backup_receipt,
)

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    IngestionRunRow,
    LakeCatalogStore,
)
from ditto_data.ingestion.waves import (
    WAVE_DEFINITIONS,
    WEEKLY_SCHEDULE_HOUR_SHANGHAI,
    WaveName,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader

__all__ = [
    "DAILY_WAVE_SCHEDULE",
    "DEFAULT_PRIOR_DAY_LOOKBACK_DAYS",
    "MAX_PRIOR_DAY_LOOKBACK_DAYS",
    "POST_CLOSE_WAVES",
    "SHANGHAI_TZ",
    "SevereDqScanResult",
    "WaveCatchupPlan",
    "WaveCatchupProbe",
]

SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
DEFAULT_PRIOR_DAY_LOOKBACK_DAYS: Final[int] = 30
MAX_PRIOR_DAY_LOOKBACK_DAYS: Final[int] = 90
_RUN_HISTORY_SCAN_LIMIT: Final[int] = 1_000

# Chronological daily trading-day wave order (Shanghai local time).
DAILY_WAVE_SCHEDULE: Final[tuple[tuple[WaveName, int, int], ...]] = (
    ("wave4", 8, 45),
    ("wave1", 17, 30),
    ("wave2", 20, 15),
    ("wave3", 22, 15),
)
POST_CLOSE_WAVES: Final[tuple[WaveName, ...]] = ("wave1", "wave2", "wave3")
_WEEKLY_CATCHUP_HOUR: Final[int] = WEEKLY_SCHEDULE_HOUR_SHANGHAI
_MONTHLY_CATCHUP_HOUR: Final[int] = 4
_SATURDAY_WEEKDAY: Final[int] = 5
_PERIODIC_WAVES: Final[frozenset[WaveName]] = frozenset({"weekly", "monthly"})

_READY_WATERMARK_STATUSES: Final[frozenset[str]] = frozenset(
    {"ready", "degraded", "optional_skip"}
)
_DONE_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"success", "degraded", "skipped"}
)
_SEVERE_DQ_SEVERITIES: Final[frozenset[str]] = frozenset(
    {"L1_REJECT_WRITE", "L2_QUARANTINE_ROW"}
)


@dataclass(frozen=True, slots=True)
class WaveCatchupPlan:
    """Ordered set of daily waves due and not yet completed for ``target_date``."""

    target_date: date
    is_trading_day: bool
    calendar_seeded: bool
    due_waves: tuple[WaveName, ...]
    missing_waves: tuple[WaveName, ...]
    catchup_items: tuple[tuple[WaveName, date], ...] = ()


@dataclass(frozen=True, slots=True)
class SevereDqScanResult:
    """Single-snapshot severe L1/L2 DQ scan result with exact scanned max ID."""

    findings: tuple[str, ...]
    scanned_max_id: int


class WaveCatchupProbe:
    """Read-only probe over reference & lake_catalog SQLite stores for catch-up."""

    def __init__(
        self,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        *,
        state_root: Path | None = None,
        backup_dir: Path | None = None,
        lake_reader: LakePartitionReader | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._state_root = state_root
        self._backup_dir = backup_dir
        self._lake_reader = lake_reader

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool | None:
        """Return trading-day status, or ``None`` if calendar is unseeded."""
        try:
            return self._reference_store.is_trading_day(day, exchange=exchange)
        except LookupError:
            return None

    def _backup_receipt_ok_for_date(self, target_date: date) -> bool:
        """Return whether a successful backup receipt covers ``target_date``."""
        if self._state_root is None:
            return True
        resolved_backup_dir = (
            self._backup_dir
            if self._backup_dir is not None
            else self._state_root / "backups" / "workstation"
        )
        receipt = latest_workstation_backup_receipt(
            self._state_root,
            backup_dir=resolved_backup_dir,
        )
        if receipt is None:
            return False
        if receipt.get("status") not in {"completed", "skipped_unchanged"}:
            return False
        raw_ts = receipt.get("checked_at") or receipt.get("created_at")
        if not isinstance(raw_ts, str) or not raw_ts:
            return False
        try:
            ts = datetime.fromisoformat(raw_ts)
        except ValueError:
            return False
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=SHANGHAI_TZ)
        return ts.astimezone(SHANGHAI_TZ).date() >= target_date

    def is_wave_complete(
        self,
        wave: WaveName,
        target_date: date,
        *,
        persisted_completed: bool = False,
        require_exact_watermark: bool = False,
    ) -> bool:
        """Return whether ``wave`` already succeeded/settled for ``target_date``."""
        spec = WAVE_DEFINITIONS[wave]
        datasets = spec.datasets
        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }

        if persisted_completed and not any(
            (wm := watermarks.get(ds)) is not None
            and wm.status in {"failed", "empty_suspect"}
            for ds in datasets
        ):
            return True

        # Waves that own post-close backup / retry responsibilities (wave3) share
        # datasets with earlier waves (e.g. etf_daily in wave1), so watermark-only
        # readiness does not prove the wave itself executed.
        # For prior trading days (``require_exact_watermark=True``), a newer
        # watermark (``latest_business_date > target_date``) does NOT prove that
        # ``target_date`` itself ran; fall through to ``ingestion_runs`` instead.
        if (
            not spec.runs_sqlite_backup
            and wave not in _PERIODIC_WAVES
            and datasets
            and all(
                (wm := watermarks.get(ds)) is not None
                and wm.latest_business_date is not None
                and (
                    wm.latest_business_date == target_date
                    if require_exact_watermark
                    else wm.latest_business_date >= target_date
                )
                and wm.status in _READY_WATERMARK_STATUSES
                for ds in datasets
            )
        ):
            return True

        runs = self._catalog_store.list_ingestion_runs(
            wave=wave, limit=_RUN_HISTORY_SCAN_LIMIT
        )
        latest_by_dataset: dict[str, str] = {}
        for run in runs:
            if run.target_date != target_date:
                continue
            latest_by_dataset.setdefault(run.dataset_key, run.status)
        if not datasets or not set(datasets).issubset(latest_by_dataset):
            return False
        if not all(latest_by_dataset[ds] in _DONE_RUN_STATUSES for ds in datasets):
            return False
        if spec.runs_sqlite_backup:
            return self._backup_receipt_ok_for_date(target_date)
        return True

    def has_failed_attempt(self, wave: WaveName, target_date: date) -> bool:
        """Return whether ``wave`` already recorded a failure for ``target_date``."""
        runs = self._catalog_store.list_ingestion_runs(
            wave=wave, limit=_RUN_HISTORY_SCAN_LIMIT
        )
        latest_by_dataset: dict[str, str] = {}
        for run in runs:
            if run.target_date != target_date:
                continue
            latest_by_dataset.setdefault(run.dataset_key, run.status)
        return any(
            status in {"failed", "empty_suspect"}
            for status in latest_by_dataset.values()
        )

    def _prev_closed_trading_day(
        self, day: date, *, exchange: str = "SSE"
    ) -> date | None:
        """Return most recent open trading day strictly before ``day``, or ``None``."""
        try:
            return self._reference_store.prev_trading_day(day, exchange=exchange)
        except LookupError:
            return None

    def _wave_needs_catchup(
        self,
        wave: WaveName,
        target_day: date,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]],
        skip_failed_waves: frozenset[tuple[str, str]],
        retryable_waves: frozenset[tuple[str, str]],
        require_exact_watermark: bool = False,
    ) -> bool:
        key = (wave, target_day.isoformat())
        if self.is_wave_complete(
            wave,
            target_day,
            persisted_completed=key in persisted_completed_waves,
            require_exact_watermark=require_exact_watermark,
        ):
            return False
        if key in skip_failed_waves:
            return False
        return key in retryable_waves or not self.has_failed_attempt(wave, target_day)

    def _list_prior_open_trading_days(
        self,
        today: date,
        *,
        max_lookback_days: int,
        exchange: str = "SSE",
    ) -> list[date]:
        """Return ascending open trading days in ``[today - lookback, prev_day]``."""
        clamped_days = max(1, min(max_lookback_days, MAX_PRIOR_DAY_LOOKBACK_DAYS))
        prev_day = self._prev_closed_trading_day(today, exchange=exchange)
        if prev_day is None or (today - prev_day).days > clamped_days:
            return []
        window_start = today - timedelta(days=clamped_days)
        try:
            open_days = sorted(
                d
                for d in self._reference_store.list_trading_days(
                    window_start, prev_day, exchange=exchange
                )
                if window_start <= d <= prev_day
            )
        except LookupError:
            open_days = []
        if not open_days:
            return [prev_day]
        return open_days

    def _load_physical_dates_for_datasets(
        self,
        datasets: tuple[str, ...],
        *,
        start_date: date,
        end_date: date,
    ) -> dict[str, frozenset[date]]:
        """Read distinct physical partition dates in ``[start_date, end_date]``."""
        if self._lake_reader is None:
            return {}
        years = {str(y) for y in range(start_date.year, end_date.year + 1)}
        present_by_ds: dict[str, frozenset[date]] = {}
        for ds in datasets:
            spec = LAKE_DATASET_SPECS.get(ds)
            if spec is None or spec.topology != "grid":
                continue
            parts = self._lake_reader.list_partitions(ds)
            if not parts:
                continue
            target_parts = (
                [p for p in parts if p in years]
                if spec.partitioned_by_year
                else ["all"]
            )
            if not target_parts:
                present_by_ds[ds] = frozenset()
                continue
            try:
                lf = self._lake_reader.scan_dataset(
                    ds, partition_keys=target_parts, columns=[spec.date_column]
                )
                dates = (
                    lf.filter(pl.col(spec.date_column).is_between(start_date, end_date))
                    .select(pl.col(spec.date_column).unique())
                    .collect()
                    .get_column(spec.date_column)
                    .drop_nulls()
                    .to_list()
                )
                present_by_ds[ds] = frozenset(d for d in dates if isinstance(d, date))
            except (OSError, ValueError, pl.exceptions.PolarsError):
                continue
        return present_by_ds

    def _has_physical_gap_for_wave_day(
        self,
        wave: WaveName,
        prior_day: date,
        *,
        physical_dates: Mapping[str, frozenset[date]],
        latest_run_status: Mapping[tuple[str, date], str],
    ) -> bool:
        """Return True if a materialized C0/C1 SSE daily table lacks ``prior_day``."""
        if not physical_dates:
            return False
        for ds in WAVE_DEFINITIONS[wave].datasets:
            spec = LAKE_DATASET_SPECS.get(ds)
            if (
                spec is None
                or spec.criticality_tier not in {"C0", "C1"}
                or spec.alignment_mode != "same_calendar_equi"
                or ds not in physical_dates
            ):
                continue
            if spec.available_from is not None and prior_day < spec.available_from:
                continue
            # Avoid infinite 60s re-catchup loops if a C1 table legitimately recorded
            # an optional_skip on an interbank-closed / holiday-mismatch session.
            if (
                spec.criticality_tier == "C1"
                and latest_run_status.get((ds, prior_day)) == "skipped"
            ):
                continue
            if prior_day not in physical_dates[ds]:
                return True
        return False

    def _is_physically_present_without_run(
        self,
        wave: WaveName,
        prior_day: date,
        *,
        most_recent_prior_day: date,
        physical_dates: Mapping[str, frozenset[date]],
        watermarks: Mapping[str, DatasetWatermarkRow],
    ) -> bool:
        """Return True when bootstrap wrote physical data covering ``prior_day``."""
        if not physical_dates:
            return False
        # For wave3 (SQLite backup wave), still allow catchup on the most recent
        # prior day if backup hasn't run, but never replay 20+ historical days
        # of backup waves after a fresh bootstrap.
        if WAVE_DEFINITIONS[wave].runs_sqlite_backup and (
            prior_day == most_recent_prior_day
        ):
            return False
        checked = 0
        for ds in WAVE_DEFINITIONS[wave].datasets:
            spec = LAKE_DATASET_SPECS.get(ds)
            if (
                spec is None
                or spec.topology != "grid"
                or (
                    spec.alignment_mode != "same_calendar_equi"
                    and ds != "etf_nav_daily"
                )
                or ds not in physical_dates
            ):
                continue
            if spec.available_from is not None and prior_day < spec.available_from:
                continue
            wm = watermarks.get(ds)
            if (
                wm is None
                or wm.status not in _READY_WATERMARK_STATUSES
                or wm.latest_business_date is None
                or wm.latest_business_date < prior_day
                or prior_day not in physical_dates[ds]
            ):
                return False
            checked += 1
        return checked > 0

    @staticmethod
    def _index_runs_by_wave(
        runs_by_wave: Mapping[WaveName, list[IngestionRunRow]],
    ) -> dict[WaveName, dict[date, dict[str, str]]]:
        indexed: dict[WaveName, dict[date, dict[str, str]]] = {}
        for wave, runs in runs_by_wave.items():
            by_date: dict[date, dict[str, str]] = {}
            for run in runs:
                if run.target_date is None:
                    continue
                by_date.setdefault(run.target_date, {}).setdefault(
                    run.dataset_key, run.status
                )
            indexed[wave] = by_date
        return indexed

    def _is_prior_wave_complete_cached(
        self,
        wave: WaveName,
        prior_day: date,
        *,
        persisted_completed: bool,
        watermarks: Mapping[str, DatasetWatermarkRow],
        day_runs: Mapping[str, str],
    ) -> bool:
        spec = WAVE_DEFINITIONS[wave]
        datasets = spec.datasets
        if persisted_completed and not any(
            (wm := watermarks.get(ds)) is not None
            and wm.status in {"failed", "empty_suspect"}
            for ds in datasets
        ):
            return True
        if (
            not spec.runs_sqlite_backup
            and datasets
            and all(
                (wm := watermarks.get(ds)) is not None
                and wm.latest_business_date == prior_day
                and wm.status in _READY_WATERMARK_STATUSES
                for ds in datasets
            )
        ):
            return True
        if not datasets or not set(datasets).issubset(day_runs):
            return False
        if not all(day_runs[ds] in _DONE_RUN_STATUSES for ds in datasets):
            return False
        if spec.runs_sqlite_backup:
            return self._backup_receipt_ok_for_date(prior_day)
        return True

    @staticmethod
    def _flatten_latest_run_status(
        runs_by_wave: Mapping[WaveName, Mapping[date, Mapping[str, str]]],
    ) -> dict[tuple[str, date], str]:
        flat: dict[tuple[str, date], str] = {}
        for by_date in runs_by_wave.values():
            for run_date, ds_map in by_date.items():
                for ds_key, st in ds_map.items():
                    flat.setdefault((ds_key, run_date), st)
        return flat

    def _prior_post_close_catchup(
        self,
        today: date,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]],
        skip_failed_waves: frozenset[tuple[str, str]],
        retryable_waves: frozenset[tuple[str, str]],
        max_lookback_days: int = DEFAULT_PRIOR_DAY_LOOKBACK_DAYS,
    ) -> list[tuple[WaveName, date]]:
        open_days = self._list_prior_open_trading_days(
            today, max_lookback_days=max_lookback_days
        )
        if not open_days:
            return []

        all_post_close_ds = tuple(
            dict.fromkeys(
                ds
                for wave in POST_CLOSE_WAVES
                for ds in WAVE_DEFINITIONS[wave].datasets
            )
        )
        physical_dates = self._load_physical_dates_for_datasets(
            all_post_close_ds,
            start_date=open_days[0],
            end_date=open_days[-1],
        )
        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }
        scan_limit = max(_RUN_HISTORY_SCAN_LIMIT, len(open_days) * 20)
        runs_by_wave = self._index_runs_by_wave(
            {
                wave: self._catalog_store.list_ingestion_runs(
                    wave=wave, limit=scan_limit
                )
                for wave in POST_CLOSE_WAVES
            }
        )
        latest_run_status = self._flatten_latest_run_status(runs_by_wave)
        most_recent_prior_day = open_days[-1]
        items: list[tuple[WaveName, date]] = []
        for prior_day in open_days:
            for wave in POST_CLOSE_WAVES:
                key = (wave, prior_day.isoformat())
                if key in skip_failed_waves:
                    continue
                day_runs = runs_by_wave[wave].get(prior_day, {})
                failed_attempt = any(
                    st in {"failed", "empty_suspect"} for st in day_runs.values()
                )
                has_hole = self._has_physical_gap_for_wave_day(
                    wave,
                    prior_day,
                    physical_dates=physical_dates,
                    latest_run_status=latest_run_status,
                )
                if not has_hole and (
                    self._is_prior_wave_complete_cached(
                        wave,
                        prior_day,
                        persisted_completed=key in persisted_completed_waves,
                        watermarks=watermarks,
                        day_runs=day_runs,
                    )
                    or (
                        not failed_attempt
                        and self._is_physically_present_without_run(
                            wave,
                            prior_day,
                            most_recent_prior_day=most_recent_prior_day,
                            physical_dates=physical_dates,
                            watermarks=watermarks,
                        )
                    )
                ):
                    continue
                if key in retryable_waves or not failed_attempt:
                    items.append((wave, prior_day))
        return items

    @staticmethod
    def _most_recent_saturday(day: date) -> date:
        days_since_sat = (day.weekday() - _SATURDAY_WEEKDAY) % 7
        return day - timedelta(days=days_since_sat)

    @staticmethod
    def _first_saturday_of_month(year: int, month: int) -> date:
        first_day = date(year, month, 1)
        offset = (_SATURDAY_WEEKDAY - first_day.weekday()) % 7
        return first_day + timedelta(days=offset)

    def _most_recent_monthly_anchor(self, shanghai_now: datetime) -> date:
        today = shanghai_now.date()
        this_month_sat = self._first_saturday_of_month(today.year, today.month)
        this_month_due = datetime(
            this_month_sat.year,
            this_month_sat.month,
            this_month_sat.day,
            _MONTHLY_CATCHUP_HOUR,
            0,
            tzinfo=SHANGHAI_TZ,
        )
        if shanghai_now >= this_month_due:
            return this_month_sat
        prev_year = today.year - 1 if today.month == 1 else today.year
        prev_month = 12 if today.month == 1 else today.month - 1
        return self._first_saturday_of_month(prev_year, prev_month)

    def _periodic_wave_catchup(
        self,
        shanghai_now: datetime,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]],
        skip_failed_waves: frozenset[tuple[str, str]],
        retryable_waves: frozenset[tuple[str, str]],
        max_lookback_days: int = DEFAULT_PRIOR_DAY_LOOKBACK_DAYS,
    ) -> list[tuple[WaveName, date]]:
        """
        Detect missed ``weekly`` (Sat 07:00 BJT) and ``monthly`` (first Sat 04:00 BJT).

        Bounded by seeded calendar coverage, ``max_lookback_days`` state retention,
        and recent trading activity so unseeded or prolonged holiday windows never
        cause spurious catch-up storms.
        """
        today = shanghai_now.date()
        clamped_days = max(1, min(max_lookback_days, MAX_PRIOR_DAY_LOOKBACK_DAYS))
        items: list[tuple[WaveName, date]] = []

        # Weekly anchor: most recent Saturday 07:00 BJT <= shanghai_now.
        sat = self._most_recent_saturday(today)
        sat_due = datetime(
            sat.year, sat.month, sat.day, _WEEKLY_CATCHUP_HOUR, 0, tzinfo=SHANGHAI_TZ
        )
        weekly_anchor = sat if shanghai_now >= sat_due else sat - timedelta(days=7)

        monthly_anchor = self._most_recent_monthly_anchor(shanghai_now)

        for wave, anchor in (
            ("weekly", weekly_anchor),
            ("monthly", monthly_anchor),
        ):
            if (today - anchor).days > clamped_days:
                continue
            if self.is_trading_day(anchor) is None:
                continue
            prev_open = self._prev_closed_trading_day(anchor)
            if prev_open is None or (today - prev_open).days > clamped_days:
                continue
            if self._wave_needs_catchup(
                wave,
                anchor,
                persisted_completed_waves=persisted_completed_waves,
                skip_failed_waves=skip_failed_waves,
                retryable_waves=retryable_waves,
                require_exact_watermark=True,
            ):
                items.append((wave, anchor))
        return items

    def _collect_prior_and_periodic_catchup(
        self,
        shanghai_now: datetime,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]],
        skip_failed_waves: frozenset[tuple[str, str]],
        retryable_waves: frozenset[tuple[str, str]],
        max_lookback_days: int,
    ) -> list[tuple[WaveName, date]]:
        items = self._prior_post_close_catchup(
            shanghai_now.date(),
            persisted_completed_waves=persisted_completed_waves,
            skip_failed_waves=skip_failed_waves,
            retryable_waves=retryable_waves,
            max_lookback_days=max_lookback_days,
        )
        items.extend(
            self._periodic_wave_catchup(
                shanghai_now,
                persisted_completed_waves=persisted_completed_waves,
                skip_failed_waves=skip_failed_waves,
                retryable_waves=retryable_waves,
                max_lookback_days=max_lookback_days,
            )
        )
        return items

    def plan_catchup(
        self,
        now: datetime,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]] = frozenset(),
        skip_failed_waves: frozenset[tuple[str, str]] = frozenset(),
        retryable_waves: frozenset[tuple[str, str]] = frozenset(),
        max_lookback_days: int = DEFAULT_PRIOR_DAY_LOOKBACK_DAYS,
    ) -> WaveCatchupPlan:
        """
        Compute chronologically ordered due & missing waves as of ``now``.

        Also inspects the most recent prior closed trading day for missed
        post-close waves (``wave1``/``wave2``/``wave3``) as well as missed
        ``weekly`` (Sat 07:00 BJT) and ``monthly`` (first Sat 04:00 BJT) waves
        so an overnight or weekend laptop sleep never drops scheduled maintenance.
        """
        shanghai_now = now.astimezone(SHANGHAI_TZ)
        today = shanghai_now.date()
        trading = self.is_trading_day(today)
        if trading is None:
            return WaveCatchupPlan(
                target_date=today,
                is_trading_day=False,
                calendar_seeded=False,
                due_waves=(),
                missing_waves=(),
                catchup_items=(),
            )

        catchup_items = self._collect_prior_and_periodic_catchup(
            shanghai_now,
            persisted_completed_waves=persisted_completed_waves,
            skip_failed_waves=skip_failed_waves,
            retryable_waves=retryable_waves,
            max_lookback_days=max_lookback_days,
        )
        if not trading:
            return WaveCatchupPlan(
                target_date=today,
                is_trading_day=False,
                calendar_seeded=True,
                due_waves=(),
                missing_waves=(),
                catchup_items=tuple(catchup_items),
            )

        due: list[WaveName] = []
        missing: list[WaveName] = []
        for wave, hour, minute in DAILY_WAVE_SCHEDULE:
            due_at = datetime(
                today.year, today.month, today.day, hour, minute, tzinfo=SHANGHAI_TZ
            )
            if shanghai_now < due_at:
                continue
            due.append(wave)
            if self._wave_needs_catchup(
                wave,
                today,
                persisted_completed_waves=persisted_completed_waves,
                skip_failed_waves=skip_failed_waves,
                retryable_waves=retryable_waves,
            ):
                missing.append(wave)
                catchup_items.append((wave, today))

        return WaveCatchupPlan(
            target_date=today,
            is_trading_day=True,
            calendar_seeded=True,
            due_waves=tuple(due),
            missing_waves=tuple(missing),
            catchup_items=tuple(catchup_items),
        )

    def scan_severe_dq_anomalies(
        self,
        *,
        since_anomaly_id: int = 0,
    ) -> SevereDqScanResult:
        """Scan L1/L2 DQ anomalies after cursor in one consistent query."""
        rows = self._catalog_store.list_dq_anomalies(limit=500)
        scanned_max_id = since_anomaly_id
        findings: list[str] = []
        for row in rows:
            scanned_max_id = max(scanned_max_id, row.anomaly_id)
            if row.anomaly_id <= since_anomaly_id:
                continue
            if row.severity not in _SEVERE_DQ_SEVERITIES:
                continue
            date_tag = f"@{row.trade_date.isoformat()}" if row.trade_date else ""
            findings.append(
                f"{row.severity}:{row.dataset_key}{date_tag}:"
                f"{row.rule_code} ({row.reason})"
            )
        return SevereDqScanResult(
            findings=tuple(findings),
            scanned_max_id=scanned_max_id,
        )

    def severe_dq_anomalies(
        self,
        target_date: date | None = None,
        *,
        since_anomaly_id: int = 0,
    ) -> tuple[str, ...]:
        """Return concise descriptions of L1/L2 DQ anomalies detected after cursor."""
        del target_date
        return self.scan_severe_dq_anomalies(since_anomaly_id=since_anomaly_id).findings

    def latest_anomaly_id(self) -> int:
        """Return highest persisted ``dq_anomalies.anomaly_id`` (0 when empty)."""
        rows = self._catalog_store.list_dq_anomalies(limit=1)
        return rows[0].anomaly_id if rows else 0
