"""Integration tests for G6A unified Web bootstrap and .bootstrap.lock coordination."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.ingestion.system_actions import (
    BootstrapExecutionConfig,
    SystemOperatorActions,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap import BootstrapSources, DataLakeBootstrap
from ditto_data.ingestion.bootstrap_lock import is_bootstrap_lock_active
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


@pytest.mark.integration
def test_web_start_bootstrap_seeds_empty_root_via_unified_engine_and_holds_lock(
    tmp_path: Path,
) -> None:
    """Empty root: Web start_bootstrap seeds calendar, instruments, aliases & lake."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    lock_observed_active_during_run = [False]
    alias_synced = [False]

    def _sample_eq(year: int) -> pl.DataFrame:
        lock_observed_active_during_run[0] = is_bootstrap_lock_active(tmp_path)
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(year, 6, 3)],
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "pre_close": [10.0],
                "volume": [1000.0],
                "amount": [10200.0],
                "adj_factor": [1.0],
                "up_limit": [11.0],
                "down_limit": [9.0],
                "limit_rule": ["NORMAL"],
                "is_suspended": [False],
                "adj_status": ["OK"],
            }
        )

    def _sync_aliases() -> int:
        alias_synced[0] = True
        return 1

    def _factory(
        _start: date, _end: date, target_datasets: tuple[str, ...]
    ) -> DataLakeBootstrap:
        return DataLakeBootstrap(
            reference_store=ref_store,
            catalog_store=cat_store,
            lake_writer=writer,
            doctor=doctor,
            sources=BootstrapSources(
                calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                instrument_fetcher=lambda: [
                    InstrumentMasterRow(
                        instrument_id=1,
                        ts_code="000001.SZ",
                        ticker="000001",
                        name="平安银行",
                        asset_class="stock",
                        exchange="SZSE",
                        list_date=date(1991, 4, 3),
                    )
                ],
                alias_syncer=_sync_aliases,
                yearly_dataset_fetcher=lambda _ds, y: _sample_eq(y),
                dataset_keys=target_datasets,
            ),
        )

    actions = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=_factory,
            state_root=tmp_path,
            fetch_lanes=4,
        ),
    )

    snap = actions.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_bar_daily",),
        run_async=False,
    )

    assert snap.status == "completed"
    assert snap.completed_datasets == 1
    assert snap.failed_datasets == 0
    assert snap.progress_pct == 100.0
    assert snap.datasets[0].dataset_key == "eq_bar_daily"
    assert snap.datasets[0].status == "succeeded"
    assert snap.datasets[0].rows_written == 1
    # Calendar, instruments, and aliases were all seeded on the empty root
    assert ref_store.is_trading_day(date(2026, 6, 3)) is True
    assert ref_store.get_instrument(1) is not None
    assert alias_synced[0] is True
    # Unified .bootstrap.lock was held during run and released cleanly afterwards
    assert lock_observed_active_during_run[0] is True
    assert is_bootstrap_lock_active(tmp_path) is False
