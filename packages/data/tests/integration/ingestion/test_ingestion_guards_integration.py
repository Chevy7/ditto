"""Integration & PIT tests for ingestion guards backed by SQLite/Parquet storage."""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap import (
    BootstrapProgressEvent,
    BootstrapSources,
    DataLakeBootstrap,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.guards import (
    EmptySuspectError,
    EmptySuspectRetryConfig,
    FuyaoEmergencyFallbackGuard,
    run_with_empty_suspect_retries,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore


@pytest.mark.integration
@pytest.mark.pit
def test_empty_suspect_refuses_to_advance_watermark_and_records_l1_anomaly(
    tmp_path: Path,
) -> None:
    catalog_store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(
        lake_root=tmp_path / "data" / "lake", catalog_store=catalog_store
    )

    good_day = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 4],
            "trade_date": [date(2026, 6, 4)] * 4,
            "open": [10.0] * 4,
            "high": [10.5] * 4,
            "low": [9.5] * 4,
            "close": [10.2] * 4,
            "pre_close": [10.0] * 4,
            "volume": [1000.0] * 4,
            "amount": [10000.0] * 4,
            "adj_factor": [1.0] * 4,
            "up_limit": [11.0] * 4,
            "down_limit": [9.0] * 4,
            "limit_rule": ["NORMAL"] * 4,
            "is_suspended": [False] * 4,
            "adj_status": ["OK"] * 4,
        }
    )
    writer.write_partition("eq_bar_daily", good_day, partition_key="2026")
    initial_gen = catalog_store.latest_generation_id("eq_bar_daily")

    attempts = 0

    def _empty_fetcher() -> pl.DataFrame:
        nonlocal attempts
        attempts += 1
        return good_day.head(0)

    with pytest.raises(EmptySuspectError) as exc_info:
        run_with_empty_suspect_retries(
            _empty_fetcher,
            config=EmptySuspectRetryConfig(
                dataset_key="eq_bar_daily",
                wave="wave1",
                target_date=date(2026, 6, 5),
                baseline_row_count=4,
                is_open_trading_day=True,
                source="fuyao_fallback",
                max_attempts=3,
                backoff_seconds=0.0,
            ),
            catalog_store=catalog_store,
        )

    assert attempts == 3
    assert exc_info.value.recorded_in_store is True
    assert exc_info.value.source == "fuyao_fallback"

    wm = catalog_store.get_watermark("eq_bar_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 4)
    assert wm.lake_generation_id == initial_gen
    assert wm.status == "empty_suspect"
    assert wm.source == "fuyao_fallback"

    runs = catalog_store.list_ingestion_runs(dataset_key="eq_bar_daily")
    assert runs[0].status == "empty_suspect"
    anomalies = catalog_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert len(anomalies) == 1
    assert anomalies[0].severity == "L1_REJECT_WRITE"
    assert anomalies[0].rule_code == "EMPTY_SUSPECT"


@pytest.mark.integration
def test_fuyao_fallback_guard_persists_and_survives_concurrent_toggles(
    tmp_path: Path,
) -> None:
    guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    assert guard.is_enabled() is False
    state = guard.set_enabled(True, reason="tushare outage > 2 days")
    assert state.enabled is True
    assert guard.is_enabled() is True
    assert guard.effective_source() == "fuyao_fallback"

    errors: list[Exception] = []

    def _toggle_worker(worker_id: int) -> None:
        try:
            for step in range(25):
                guard.set_enabled(
                    (worker_id + step) % 2 == 0,
                    reason=f"w{worker_id}-s{step}",
                )
                _ = guard.get_state()
        except Exception as exc:  # pragma: no cover - asserted empty
            errors.append(exc)

    threads = [threading.Thread(target=_toggle_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert not errors
    final_state = guard.get_state()
    assert final_state.source in {"tushare", "fuyao_fallback"}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("dataset", "is_open", "missing"),
    [
        ("eq_moneyflow_daily", True, True),
        ("eq_moneyflow_daily", False, False),
        ("corp_repurchase_events", True, False),
    ],
)
def test_empty_heal_never_clears_an_expected_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dataset: str,
    *,
    is_open: bool,
    missing: bool,
) -> None:
    ref, cat = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=root, catalog_store=cat)
    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root=root),
        catalog_store=cat,
        reference_store=ref,
    )
    writes: list[str] = []

    def deny_write(key: str, *_args: object, **_kwargs: object) -> None:
        writes.append(key)
        raise PermissionError("Permission denied")

    monkeypatch.setattr(writer, "write_yearly_frame", deny_write)
    monkeypatch.setattr(writer, "write_partition", deny_write)
    events: list[BootstrapProgressEvent] = []
    attempts: list[int] = []

    def fetch(_key: str, year: int) -> pl.DataFrame:
        attempts.append(year)
        if len(attempts) == 1:
            return pl.DataFrame({"trade_date": [date(year, 6, 3)]})
        return pl.DataFrame()

    bootstrap = DataLakeBootstrap(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), is_open)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=fetch,
            dataset_keys=(dataset,),
        ),
    )
    report = bootstrap.run(
        start_year=2026,
        end_year=2026,
        continue_on_error=True,
        raise_on_unresolved=False,
        on_progress=events.append,
    )
    assert attempts == [2026, 2026]
    assert writes == [dataset]
    assert not report.degraded_datasets
    assert bool(report.failed_partitions) is missing
    assert report.healed_partitions == int(not missing)
    assert [e.status for e in events if e.phase == "heal_pass"][-1] == (
        "failed" if missing else "succeeded"
    )
    assert not cat.load_bootstrap_checkpoint()
    assert cat.get_watermark(dataset) is None
