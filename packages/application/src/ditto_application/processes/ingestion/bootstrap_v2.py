"""Resumable cold-start bootstrap for Data Layer v2."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, cast

import orjson
import polars as pl
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.doctor_v2 import (
    DataLakeDoctorV2,
    DoctorReport,
)

__all__ = [
    "BootstrapReport",
    "BootstrapSources",
    "DataLakeBootstrapV2",
]

_CHECKPOINT_FILENAME: Final[str] = "bootstrap_v2_checkpoint.json"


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


class DataLakeBootstrapV2:
    """Resumable cold-start orchestrator persisting ``(dataset, year)`` checkpoints."""

    def __init__(
        self,
        *,
        control_store: StateControlStore,
        lake_writer: LakePartitionWriter,
        doctor: DataLakeDoctorV2,
        sources: BootstrapSources,
    ) -> None:
        self._store = control_store
        self._writer = lake_writer
        self._doctor = doctor
        self._calendar_fetcher = sources.calendar_fetcher
        self._instrument_fetcher = sources.instrument_fetcher
        self._yearly_fetcher = sources.yearly_dataset_fetcher
        self._dataset_keys = tuple(sources.dataset_keys)
        self._exchange = sources.exchange
        self._checkpoint_path = self._store.state_root / _CHECKPOINT_FILENAME

    def _load_completed_keys(self) -> set[str]:
        if not self._checkpoint_path.exists():
            return set()
        raw_obj: object = orjson.loads(self._checkpoint_path.read_bytes())
        if not isinstance(raw_obj, dict):
            return set()
        raw_dict = cast(dict[str, object], raw_obj)
        items = raw_dict.get("completed")
        if not isinstance(items, list):
            return set()
        return {str(item) for item in cast(list[object], items)}

    def _save_completed_keys(self, completed: set[str]) -> None:
        payload = orjson.dumps({"completed": sorted(completed)})
        tmp_path = self._store.state_root / f".{_CHECKPOINT_FILENAME}.tmp.{os.getpid()}"
        tmp_path.write_bytes(payload)
        tmp_path.replace(self._checkpoint_path)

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
            raise AppProcessError(msg)
        started = time.monotonic()

        completed: set[str] = set() if reset_checkpoint else self._load_completed_keys()
        if reset_checkpoint and self._checkpoint_path.exists():
            self._checkpoint_path.unlink()

        # Phase 1: Trading calendar
        cal_count = self._store.upsert_trading_calendar(
            self._exchange, self._calendar_fetcher()
        )
        # Phase 2: Instrument master
        inst_count = self._store.upsert_instruments(self._instrument_fetcher())

        # Phase 3: Resumable yearly backfill
        skipped_count = 0
        for dataset_key in self._dataset_keys:
            spec = LAKE_DATASET_SPECS[dataset_key]
            if not spec.partitioned_by_year:
                token = f"{dataset_key}:all"
                if token in completed:
                    skipped_count += 1
                    continue
                frame = self._yearly_fetcher(dataset_key, end_year)
                if not frame.is_empty():
                    self._writer.write_partition(
                        dataset_key,
                        frame,
                        partition_key="all",
                        merge_existing=True,
                    )
                completed.add(token)
                self._save_completed_keys(completed)
                continue

            for year in range(start_year, end_year + 1):
                token = f"{dataset_key}:{year}"
                if token in completed:
                    skipped_count += 1
                    continue
                frame = self._yearly_fetcher(dataset_key, year)
                if not frame.is_empty():
                    self._writer.write_partition(
                        dataset_key,
                        frame,
                        partition_key=str(year),
                        merge_existing=True,
                    )
                completed.add(token)
                self._save_completed_keys(completed)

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
