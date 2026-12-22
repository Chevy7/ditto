"""Resumable cold-start bootstrap for Data Layer v2."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import InstrumentMasterRow

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.doctor import (
    DataLakeDoctor,
    DoctorReport,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.writer import (
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore

__all__ = [
    "BootstrapReport",
    "BootstrapSources",
    "DataLakeBootstrap",
]


@dataclass(frozen=True, slots=True)
class BootstrapReport:
    """Summary of one Data Layer v2 resumable bootstrap execution."""

    ok: bool
    calendar_days_synced: int
    instruments_synced: int
    completed_partitions: int
    skipped_from_checkpoint: int
    duration_ms: float
    doctor_report: DoctorReport


@dataclass(frozen=True, slots=True)
class BootstrapSources:
    """Injected source fetchers and target datasets for cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: Sequence[str]
    exchange: str = "SSE"
    alias_syncer: Callable[[], int] | None = None


_BOOTSTRAP_COALESCE_COLUMNS: dict[str, tuple[str, ...]] = {
    "eq_margin_daily": (
        "margin_buy_balance",
        "margin_buy_amount",
        "margin_repay_amount",
        "short_sell_balance",
        "short_sell_volume",
        "short_sell_balance_shares",
        "total_margin_short_balance",
    ),
    "etf_nav_daily": (
        "unit_nav",
        "accum_nav",
        "fund_shares",
        "share_available_date",
    ),
}


class DataLakeBootstrap:
    """Resumable cold-start orchestrator persisting ``(dataset, year)`` checkpoints."""

    def __init__(
        self,
        *,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        lake_writer: LakePartitionWriter,
        doctor: DataLakeDoctor,
        sources: BootstrapSources,
        dq_gate: LakeDQGateService | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._writer = lake_writer
        self._doctor = doctor
        self._dq_gate = dq_gate
        self._calendar_fetcher = sources.calendar_fetcher
        self._instrument_fetcher = sources.instrument_fetcher
        self._alias_syncer = sources.alias_syncer
        self._yearly_fetcher = sources.yearly_dataset_fetcher
        self._dataset_keys = tuple(sources.dataset_keys)
        self._exchange = sources.exchange

    def _commit_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        yearly: bool,
    ) -> list[LakeWriteReceipt]:
        target_frame = frame
        coalesce_cols = _BOOTSTRAP_COALESCE_COLUMNS.get(dataset_key)
        options: LakeWriteOptions | None = (
            LakeWriteOptions(merge_existing=True, coalesce_columns=coalesce_cols)
            if coalesce_cols is not None
            else None
        )
        if self._dq_gate is not None:
            gate_outcome = self._dq_gate.evaluate(dataset_key, frame)
            target_frame = gate_outcome.frame
            wm_status: Literal["ready", "degraded"] = (
                "degraded" if gate_outcome.status == "degraded" else "ready"
            )
            options = LakeWriteOptions(
                status=wm_status,
                degraded_reason=gate_outcome.degraded_reason,
                merge_existing=True,
                coalesce_columns=coalesce_cols,
            )
        if yearly:
            return self._writer.write_yearly_frame(
                dataset_key,
                target_frame,
                merge_existing=True,
                options=options,
            )
        return [
            self._writer.write_partition(
                dataset_key,
                target_frame,
                partition_key="all",
                merge_existing=True,
                options=options,
            )
        ]

    def _backfill_dataset(
        self,
        dataset_key: str,
        *,
        start_year: int,
        end_year: int,
        completed: set[str],
    ) -> int:
        spec = LAKE_DATASET_SPECS[dataset_key]
        if not spec.partitioned_by_year:
            token = f"{dataset_key}:all:{start_year}-{end_year}"
            if token in completed:
                return 1
            frame = self._yearly_fetcher(dataset_key, end_year)
            if not frame.is_empty() and self._commit_frame(
                dataset_key, frame, yearly=False
            ):
                completed.add(token)
                self._catalog_store.save_bootstrap_checkpoint(completed)
            return 0

        skipped = 0
        eff_start_year = (
            max(2007, start_year - 2)
            if dataset_key == "fin_statement_vintages"
            else start_year
        )
        for year in range(eff_start_year, end_year + 1):
            if spec.available_from is not None and year < spec.available_from.year:
                continue
            token = f"{dataset_key}:{year}"
            if token in completed:
                skipped += 1
                continue
            frame = self._yearly_fetcher(dataset_key, year)
            if not frame.is_empty() and self._commit_frame(
                dataset_key, frame, yearly=True
            ):
                completed.add(token)
                self._catalog_store.save_bootstrap_checkpoint(completed)
        return skipped

    def run(
        self,
        *,
        start_year: int,
        end_year: int,
        reset_checkpoint: bool = False,
    ) -> BootstrapReport:
        """Execute resumable 4-phase cold-start bootstrap."""
        if end_year < start_year:
            msg = f"end_year ({end_year}) must be >= start_year ({start_year})"
            raise DataError(msg)
        started = time.monotonic()

        if reset_checkpoint:
            self._catalog_store.clear_bootstrap_checkpoint()
            completed: set[str] = set()
        else:
            completed = self._catalog_store.load_bootstrap_checkpoint()

        # Phase 1: Trading calendar
        cal_count = self._reference_store.upsert_trading_calendar(
            self._exchange, self._calendar_fetcher()
        )
        # Phase 2: Instrument master & BSE code aliases
        inst_count = self._reference_store.upsert_instruments(
            self._instrument_fetcher()
        )
        if self._alias_syncer is not None:
            self._alias_syncer()

        # Phase 3: Resumable yearly backfill (only checkpoint non-empty writes)
        skipped_count = 0
        for dataset_key in self._dataset_keys:
            skipped_count += self._backfill_dataset(
                dataset_key,
                start_year=start_year,
                end_year=end_year,
                completed=completed,
            )

        # Phase 4: Run doctor verification
        doctor_report = self._doctor.run()
        return BootstrapReport(
            ok=doctor_report.ok,
            calendar_days_synced=cal_count,
            instruments_synced=inst_count,
            completed_partitions=len(completed),
            skipped_from_checkpoint=skipped_count,
            duration_ms=(time.monotonic() - started) * 1000.0,
            doctor_report=doctor_report,
        )
