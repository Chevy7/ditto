"""Targeted idempotent calendar-hole self-healing service (ditto data heal-holes)."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ditto_platform.foundation import logger

from ditto_data.ingestion.doctor import (
    CalendarHoleAuditEntry,
    DataLakeDoctor,
    DoctorReport,
)
from ditto_data.ingestion.wave_scheduler import DataLakeWaveScheduler
from ditto_data.lake.layout import LAKE_DATASET_SPECS

__all__ = [
    "DEFAULT_MAX_HEAL_HOLES",
    "DataLakeHoleHealer",
    "HoleHealDatasetResult",
    "HoleHealReport",
]

DEFAULT_MAX_HEAL_HOLES: int = 60


@dataclass(frozen=True, slots=True)
class HoleHealDatasetResult:
    """Per-dataset outcome produced by :class:`DataLakeHoleHealer`."""

    dataset_key: str
    criticality_tier: str
    detected_missing_dates: tuple[date, ...]
    attempted_dates: tuple[date, ...]
    healed_dates: tuple[date, ...]
    failed_dates: tuple[date, ...]
    remaining_missing_dates: tuple[date, ...]
    error_messages: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HoleHealReport:
    """Structured summary of one ``ditto data heal-holes`` execution."""

    ok: bool
    is_dry_run: bool
    total_detected_holes: int
    total_attempted_holes: int
    total_healed_holes: int
    total_remaining_holes: int
    capped_holes: int
    duration_ms: float
    datasets: tuple[HoleHealDatasetResult, ...]
    doctor_report: DoctorReport | None = None


def _topological_heal_order(
    entries: Sequence[CalendarHoleAuditEntry],
) -> list[CalendarHoleAuditEntry]:
    """Order hole entries by criticality tier with hard upstreams healed first."""
    by_key = {entry.dataset_key: entry for entry in entries}
    ordered: list[CalendarHoleAuditEntry] = []
    visited: set[str] = set()

    def _visit(ds: str) -> None:
        if ds in visited or ds not in by_key:
            return
        visited.add(ds)
        spec = LAKE_DATASET_SPECS.get(ds)
        if spec is not None:
            for dep in spec.hard_dependencies:
                _visit(dep)
        ordered.append(by_key[ds])

    ranked = sorted(
        entries,
        key=lambda e: (
            LAKE_DATASET_SPECS[e.dataset_key].criticality_tier_rank
            if e.dataset_key in LAKE_DATASET_SPECS
            else 99,
            e.dataset_key,
        ),
    )
    for entry in ranked:
        _visit(entry.dataset_key)
    return ordered


class DataLakeHoleHealer:
    """Detect internal trading-calendar holes via ``Doctor`` and heal idempotently."""

    def __init__(
        self,
        *,
        doctor: DataLakeDoctor,
        scheduler: DataLakeWaveScheduler,
    ) -> None:
        self._doctor = doctor
        self._scheduler = scheduler

    def _heal_single_entry(
        self,
        entry: CalendarHoleAuditEntry,
        *,
        to_heal: tuple[date, ...],
        unhealed_dates_by_ds: dict[str, set[date]],
        allow_historical_rewrite: bool,
    ) -> tuple[list[date], list[date], list[date], list[str]]:
        attempted: list[date] = []
        healed: list[date] = []
        failed: list[date] = []
        errors: list[str] = []
        spec = LAKE_DATASET_SPECS.get(entry.dataset_key)
        hard_deps = spec.hard_dependencies if spec is not None else ()
        for missing_day in to_heal:
            blocking_dep = next(
                (
                    dep
                    for dep in hard_deps
                    if missing_day in unhealed_dates_by_ds.get(dep, set())
                ),
                None,
            )
            if blocking_dep is not None:
                failed.append(missing_day)
                errors.append(
                    f"{missing_day.isoformat()}: BLOCKED_BY_UPSTREAM:{blocking_dep}"
                )
                continue
            attempted.append(missing_day)
            # Use wave="heal_holes" so wave4 T-1 overrides (eq_margin_daily /
            # idx_global_bar_daily) do not shift fetch_date away from missing_day.
            outcome = self._scheduler.run_single_dataset(
                entry.dataset_key,
                target_date=missing_day,
                wave="heal_holes",
                allow_historical_rewrite=allow_historical_rewrite,
                preserve_watermark_on_failure=True,
            )
            if outcome.status in {"success", "degraded"}:
                healed.append(missing_day)
                unhealed_dates_by_ds[entry.dataset_key].discard(missing_day)
            else:
                failed.append(missing_day)
                if outcome.error_message:
                    errors.append(f"{missing_day.isoformat()}: {outcome.error_message}")
        return attempted, healed, failed, errors

    def heal(
        self,
        *,
        datasets: Sequence[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        max_holes: int = DEFAULT_MAX_HEAL_HOLES,
        dry_run: bool = False,
        allow_historical_rewrite: bool = False,
    ) -> HoleHealReport:
        """Audit missing sessions and idempotently backfill up to ``max_holes``."""
        if max_holes < 1:
            msg = f"max_holes must be >= 1, got {max_holes}"
            raise ValueError(msg)
        started = time.monotonic()

        initial_audit = self._doctor.calendar_hole_audit(
            datasets=datasets,
            start_date=start_date,
            end_date=end_date,
        )
        entries_with_holes = _topological_heal_order(
            [e for e in initial_audit if e.missing_sessions]
        )
        total_detected = sum(len(e.missing_sessions) for e in entries_with_holes)

        if dry_run or total_detected == 0:
            dry_results = tuple(
                HoleHealDatasetResult(
                    dataset_key=entry.dataset_key,
                    criticality_tier=entry.criticality_tier,
                    detected_missing_dates=entry.missing_sessions,
                    attempted_dates=(),
                    healed_dates=(),
                    failed_dates=(),
                    remaining_missing_dates=entry.missing_sessions,
                )
                for entry in entries_with_holes
            )
            return HoleHealReport(
                ok=total_detected == 0 or dry_run,
                is_dry_run=dry_run,
                total_detected_holes=total_detected,
                total_attempted_holes=0,
                total_healed_holes=0,
                total_remaining_holes=total_detected,
                capped_holes=max(0, total_detected - max_holes),
                duration_ms=(time.monotonic() - started) * 1000.0,
                datasets=dry_results,
                doctor_report=None,
            )

        remaining_budget = max_holes
        per_ds_attempts: dict[
            str, tuple[list[date], list[date], list[date], list[str]]
        ] = {}
        unhealed_dates_by_ds: dict[str, set[date]] = {
            e.dataset_key: set(e.missing_sessions) for e in entries_with_holes
        }
        total_attempted = 0
        total_healed = 0

        for entry in entries_with_holes:
            to_heal = entry.missing_sessions[:remaining_budget]
            remaining_budget = max(0, remaining_budget - len(to_heal))
            attempted, healed, failed, errors = self._heal_single_entry(
                entry,
                to_heal=to_heal,
                unhealed_dates_by_ds=unhealed_dates_by_ds,
                allow_historical_rewrite=allow_historical_rewrite,
            )
            total_attempted += len(attempted)
            total_healed += len(healed)
            per_ds_attempts[entry.dataset_key] = (attempted, healed, failed, errors)

        doctor_report = self._doctor.run()
        post_audit = {
            e.dataset_key: e
            for e in self._doctor.calendar_hole_audit(
                datasets=[e.dataset_key for e in entries_with_holes],
                start_date=start_date,
                end_date=end_date,
            )
        }
        results: list[HoleHealDatasetResult] = []
        total_remaining = 0
        for entry in entries_with_holes:
            attempted, healed, failed, errors = per_ds_attempts[entry.dataset_key]
            after_entry = post_audit.get(entry.dataset_key)
            remaining_dates = (
                after_entry.missing_sessions if after_entry is not None else ()
            )
            total_remaining += len(remaining_dates)
            results.append(
                HoleHealDatasetResult(
                    dataset_key=entry.dataset_key,
                    criticality_tier=entry.criticality_tier,
                    detected_missing_dates=entry.missing_sessions,
                    attempted_dates=tuple(attempted),
                    healed_dates=tuple(healed),
                    failed_dates=tuple(failed),
                    remaining_missing_dates=remaining_dates,
                    error_messages=tuple(errors),
                )
            )

        is_scoped = (
            datasets is not None or start_date is not None or end_date is not None
        )
        doctor_healthy = (
            all(
                c.status != "fail"
                for c in doctor_report.checks
                if c.name != "calendar_hole_audit"
            )
            if is_scoped
            else doctor_report.ok
        )
        logger.info(
            "Completed calendar hole healing run",
            event="lake_heal_holes_completed",
            detected=total_detected,
            attempted=total_attempted,
            healed=total_healed,
            remaining=total_remaining,
            doctor_ok=doctor_report.ok,
        )
        return HoleHealReport(
            ok=total_remaining == 0 and doctor_healthy,
            is_dry_run=False,
            total_detected_holes=total_detected,
            total_attempted_holes=total_attempted,
            total_healed_holes=total_healed,
            total_remaining_holes=total_remaining,
            capped_holes=max(0, total_detected - max_holes),
            duration_ms=(time.monotonic() - started) * 1000.0,
            datasets=tuple(results),
            doctor_report=doctor_report,
        )
