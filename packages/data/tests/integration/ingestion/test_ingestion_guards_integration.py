"""Integration & PIT tests for ingestion guards backed by SQLite/Parquet storage."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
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
from ditto_data.quality.lake_dq_gate import LakeDQGateOutcome, LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.sources.base import SourceFetchError
from ditto_kernel.exceptions import DataError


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
        ("fut_index_basis_daily", True, True),
        ("fut_index_basis_daily", None, True),
        ("eq_moneyflow_daily", None, True),
        ("corp_repurchase_events", True, False),
    ],
)
def test_empty_heal_never_clears_an_expected_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dataset: str,
    *,
    is_open: bool | None,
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
    calendar = (
        []
        if is_open is None
        else [(date(2026, 1, 1) + timedelta(days=n), is_open) for n in range(365)]
    )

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
            calendar_fetcher=lambda: calendar,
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


@pytest.mark.integration
@pytest.mark.parametrize(
    ("dataset", "start", "end", "calendar", "reason"),
    [
        ("rate_cn_yield_daily", 2024, 2025, [(date(2024, 1, 2), True)], "open trading"),
        (
            "fut_index_basis_daily",
            2024,
            2024,
            [(date(2024, 1, 2), True)],
            "open trading",
        ),
        ("fut_index_basis_daily", 2009, 2009, [(date(2009, 1, 5), True)], None),
        ("rate_cn_yield_daily", 2024, 2024, [], "calendar"),
        ("eq_moneyflow_daily", 2024, 2024, [(date(2024, 1, 1), False)], "calendar"),
        ("corp_repurchase_events", 2024, 2024, [], None),
    ],
)
def test_empty_initial_fetch_respects_the_effective_calendar(
    tmp_path: Path,
    dataset: str,
    start: int,
    end: int,
    calendar: list[tuple[date, bool]],
    reason: str | None,
) -> None:
    ref, cat = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    root = tmp_path / "lake"
    events: list[BootstrapProgressEvent] = []
    attempts: list[int] = []

    def fetch(_key: str, year: int) -> pl.DataFrame:
        attempts.append(year)
        return pl.DataFrame()

    report = DataLakeBootstrap(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=LakePartitionWriter(lake_root=root, catalog_store=cat),
        doctor=DataLakeDoctor(
            lake_reader=LakePartitionReader(lake_root=root),
            catalog_store=cat,
            reference_store=ref,
        ),
        sources=BootstrapSources(
            calendar_fetcher=lambda: calendar,
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=fetch,
            dataset_keys=(dataset,),
        ),
    ).run(start_year=start, end_year=end, on_progress=events.append)
    assert attempts == [end]
    assert not cat.load_bootstrap_checkpoint()
    assert cat.get_watermark(dataset) is None
    assert not report.healed_partitions
    status = [e.status for e in events if e.phase == "dataset"][-1]
    if reason is None:
        assert status == "succeeded"
        assert not report.failed_partitions
    else:
        assert not report.ok
        assert status == "failed"
        (failure,) = report.failed_partitions
        assert failure.dataset_key == dataset
        assert failure.year == (end if dataset == "eq_moneyflow_daily" else None)
        assert reason in failure.error


@pytest.mark.integration
@pytest.mark.parametrize("filtered", [True, False])
def test_unresolved_heal_and_initial_gaps_are_both_in_the_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    filtered: bool,
) -> None:
    ref, cat = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    root = tmp_path / "lake"

    gate = LakeDQGateService(catalog_store=cat)

    def drop_rows(
        _key: str, frame: pl.DataFrame, **_kwargs: object
    ) -> LakeDQGateOutcome:
        return LakeDQGateOutcome(
            frame=frame.head(0),
            status="ready",
            degraded_reason=None,
            quarantined_anomalies=(),
            business_issues=(),
        )

    monkeypatch.setattr(gate, "evaluate", drop_rows)

    def fetch(key: str, _year: int) -> pl.DataFrame:
        if key == "eq_moneyflow_daily":
            raise RuntimeError("offline")
        if filtered:
            return pl.DataFrame({"trade_date": [date(2024, 1, 2)]})
        return pl.DataFrame()

    bootstrap = DataLakeBootstrap(
        reference_store=ref,
        dq_gate=gate,
        catalog_store=cat,
        lake_writer=LakePartitionWriter(lake_root=root, catalog_store=cat),
        doctor=DataLakeDoctor(
            lake_reader=LakePartitionReader(lake_root=root),
            catalog_store=cat,
            reference_store=ref,
        ),
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2024, 1, 2), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=fetch,
            dataset_keys=("eq_moneyflow_daily", "rate_cn_yield_daily"),
        ),
    )
    with pytest.raises(DataError) as error:
        bootstrap.run(start_year=2024, end_year=2024, continue_on_error=True)
    assert "eq_moneyflow_daily:2024" in str(error.value)
    assert "rate_cn_yield_daily:all" in str(error.value)
    assert "no published rows" in str(error.value)
    assert not cat.load_bootstrap_checkpoint()
    assert cat.get_watermark("rate_cn_yield_daily") is None


@pytest.mark.integration
@pytest.mark.parametrize(
    "bad",
    [
        pl.DataFrame({"cal_date": ["20250102"]}),
        pl.DataFrame({"is_open": [0]}),
        pl.DataFrame({"cal_date": ["20250102"], "is_open": [0.3]}),
        pl.DataFrame({"cal_date": ["20250102"], "is_open": [None]}),
        pl.DataFrame({"cal_date": ["20250102"], "is_open": [""]}),
        pl.DataFrame({"cal_date": ["20250102"], "is_open": [2]}),
        pl.DataFrame({"cal_date": ["20250102", "20250102"], "is_open": [1, 0]}),
    ],
)
def test_calendar_input_cannot_turn_unknown_or_conflicting_days_into_closures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad: pl.DataFrame,
) -> None:
    class Client:
        def __enter__(self) -> Client:
            return self

        def __exit__(self, *_args: object) -> None:
            pass

        def query(self, *_args: object, **_kwargs: object) -> pl.DataFrame:
            return bad

    monkeypatch.setattr(
        lake_runtime, "_make_tushare_client", lambda _settings: Client()
    )
    ref = ReferenceStore(tmp_path)
    day = date(2025, 1, 2)
    ref.upsert_trading_calendar("SSE", [(day, True)])
    settings = DataSourceSettings(tushare_token="fixture")
    fetchers = lake_runtime.build_lake_bootstrap_fetchers(
        reference_store=ref,
        catalog_store=LakeCatalogStore(tmp_path),
        source_settings=settings,
        year_range=(2025, 2025),
        dataset_keys=("eq_bar_daily",),
    )
    with pytest.raises(SourceFetchError) as bootstrap:
        list(fetchers.calendar_fetcher())
    assert bootstrap.value.details["failure_code"] == "SOURCE_CONTRACT_ERROR"
    with pytest.raises(SourceFetchError) as refresh:
        lake_runtime.refresh_trading_calendar(
            reference_store=ref, source_settings=settings, target_date=day
        )
    assert refresh.value.details["retryable"] is False
    assert ref.is_trading_day(day)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("heal", [False, True])
def test_empty_single_file_uses_the_original_request_cutoff_across_midnight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    heal: bool,
) -> None:
    ref, cat = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    root = tmp_path / "lake"
    as_of = date(2025, 1, 1)
    monkeypatch.setattr(lake_runtime, "_today", lambda: as_of)
    key = "fut_index_basis_daily"
    fetchers = lake_runtime.build_lake_bootstrap_fetchers(
        reference_store=ref,
        catalog_store=cat,
        source_settings=DataSourceSettings(tushare_token="fixture"),
        year_range=(2025, 2025),
        dataset_keys=(key,),
    )
    as_of = date(2025, 1, 2)
    attempts: list[int] = []

    def fetch(_key: str, year: int) -> pl.DataFrame:
        attempts.append(year)
        if heal and len(attempts) == 1:
            raise RuntimeError("temporary disk failure")
        return pl.DataFrame()

    sources = replace(
        fetchers,
        calendar_fetcher=lambda: [(date(2025, 1, 1), False), (as_of, True)],
        instrument_fetcher=lambda: [],
        alias_syncer=None,
        yearly_dataset_fetcher=fetch,
    )
    result = DataLakeBootstrap(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=LakePartitionWriter(lake_root=root, catalog_store=cat),
        doctor=DataLakeDoctor(
            lake_reader=LakePartitionReader(lake_root=root),
            reference_store=ref,
            catalog_store=cat,
        ),
        sources=sources.as_sources(),
    ).run(
        start_year=2025,
        end_year=2025,
        continue_on_error=True,
        raise_on_unresolved=False,
    )
    assert attempts == [2025] * (1 + int(heal))
    assert not result.failed_partitions
    assert result.healed_partitions == int(heal)
    assert not cat.load_bootstrap_checkpoint()
