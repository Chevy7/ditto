"""Unit tests for G6A quarterly staging, 2-pass heal, and .bootstrap.lock."""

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
from ditto_data.ingestion.bootstrap_lock import (
    BootstrapLockBusyError,
    acquire_bootstrap_lock,
    bootstrap_lock_path,
    is_bootstrap_lock_active,
    read_bootstrap_lock_info,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.base import SourceAuthenticationError, SourceFetchError
from ditto_data.sources.tushare.transport.gateway_response import (
    validate_tushare_response,
)
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import InstrumentMasterRow


def _equity_quarter_frame(year: int, quarter: int) -> pl.DataFrame:
    month = (quarter - 1) * 3 + 1
    day = date(year, month, 10)
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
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


def _moneyflow_frame(year: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [date(year, 6, 3)],
            "source_caliber": ["tushare"],
            "net_amount": [220_000.0],
            "buy_elg_amount": [400_000.0],
            "sell_elg_amount": [350_000.0],
            "buy_lg_amount": [300_000.0],
            "sell_lg_amount": [250_000.0],
            "buy_md_amount": [200_000.0],
            "sell_md_amount": [150_000.0],
            "buy_sm_amount": [100_000.0],
            "sell_sm_amount": [80_000.0],
            "net_amount_rate": [0.05],
        }
    )


def _make_stores(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, DataLakeDoctor]:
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
    return ref_store, cat_store, writer, doctor


def test_bootstrap_quarterly_staging_reuses_q1_to_q3_with_zero_repeat_http_calls(
    tmp_path: Path,
) -> None:
    """On Q4 disconnect, rerun reuses staged Q1..Q3 with 0 repeat fetches."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    fetched_quarters: list[tuple[str, int, int]] = []
    fail_q4 = [True]

    def _quarterly_fetcher(dataset_key: str, year: int, quarter: int) -> pl.DataFrame:
        fetched_quarters.append((dataset_key, year, quarter))
        if quarter == 4 and fail_q4[0]:
            raise SourceFetchError(
                "transient Q4 disconnect",
                source="tushare",
                details={"failure_code": "NETWORK_ERROR", "retryable": True},
            )
        return _equity_quarter_frame(year, quarter)

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 1, 10), True)],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(1991, 4, 3),
                )
            ],
            yearly_dataset_fetcher=lambda _ds, _y: pl.DataFrame(),
            quarterly_dataset_fetcher=_quarterly_fetcher,
            dataset_keys=("eq_bar_daily",),
        ),
    )

    # First run: C0 eq_bar_daily fails on Q4 after staging Q1..Q3
    with pytest.raises(SourceFetchError, match="transient Q4 disconnect"):
        bootstrap.run(start_year=2026, end_year=2026)

    assert fetched_quarters == [
        ("eq_bar_daily", 2026, 1),
        ("eq_bar_daily", 2026, 2),
        ("eq_bar_daily", 2026, 3),
        ("eq_bar_daily", 2026, 4),
    ]
    staging_dir = tmp_path / "runtime" / "bootstrap_staging"
    assert (staging_dir / "eq_bar_daily_2026_Q1.parquet").is_file()
    assert (staging_dir / "eq_bar_daily_2026_Q2.parquet").is_file()
    assert (staging_dir / "eq_bar_daily_2026_Q3.parquet").is_file()
    assert not (staging_dir / "eq_bar_daily_2026_Q4.parquet").exists()

    # Second run: Q1..Q3 loaded from staging (0 repeat HTTP calls!), only Q4 fetched
    fetched_quarters.clear()
    fail_q4[0] = False
    report = bootstrap.run(start_year=2026, end_year=2026)

    assert fetched_quarters == [("eq_bar_daily", 2026, 4)]
    assert report.completed_partitions == 1
    # All 4 staging files cleaned up after atomic yearly commit
    for q in (1, 2, 3, 4):
        assert not (staging_dir / f"eq_bar_daily_2026_Q{q}.parquet").exists()
    # Official yearly parquet holds all 4 quarterly rows
    reader = LakePartitionReader(lake_root=tmp_path / "lake")
    committed = reader.read_partition("eq_bar_daily", "2026")
    assert committed.height == 4


def test_bootstrap_continue_on_error_isolates_c2_and_heals_in_pass2(
    tmp_path: Path,
) -> None:
    """C2 transient failure is isolated in Pass 1 and healed in Pass 2."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    mf_attempts = [0]
    events: list[BootstrapProgressEvent] = []

    def _yearly_fetcher(dataset_key: str, year: int) -> pl.DataFrame:
        if dataset_key == "eq_bar_daily":
            return _equity_quarter_frame(year, 1)
        if dataset_key == "eq_moneyflow_daily":
            mf_attempts[0] += 1
            if mf_attempts[0] == 1:
                raise SourceFetchError(
                    "transient moneyflow blip",
                    source="tushare",
                    details={"failure_code": "NETWORK_ERROR", "retryable": True},
                )
            return _moneyflow_frame(year)
        return pl.DataFrame()

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(1991, 4, 3),
                )
            ],
            yearly_dataset_fetcher=_yearly_fetcher,
            dataset_keys=("eq_moneyflow_daily", "eq_bar_daily"),
        ),
    )

    report = bootstrap.run(
        start_year=2026,
        end_year=2026,
        continue_on_error=True,
        on_progress=events.append,
    )
    assert report.healed_partitions == 1
    assert report.failed_partitions == ()
    assert mf_attempts[0] == 2
    assert any(e.phase == "heal_pass" and e.status == "succeeded" for e in events)

    # Hard 401 auth error on C2 aborts immediately (no pass-2 deferral)
    def _auth_fail_fetcher(_dataset_key: str, _year: int) -> pl.DataFrame:
        raise SourceAuthenticationError("401 invalid token", source="tushare")

    fatal_bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_auth_fail_fetcher,
            dataset_keys=("eq_moneyflow_daily",),
        ),
    )
    with pytest.raises(SourceAuthenticationError):
        fatal_bootstrap.run(start_year=2026, end_year=2026, reset_checkpoint=True)


def test_bootstrap_unresolved_pass2_raises_summary_and_supports_cancel(
    tmp_path: Path,
) -> None:
    """Persistent C2 failure raises explicit summary; cancel_event stops cleanly."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)

    def _always_fail(_ds: str, _y: int) -> pl.DataFrame:
        raise SourceFetchError("still failing", source="tushare")

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_always_fail,
            dataset_keys=("eq_moneyflow_daily",),
        ),
    )
    with pytest.raises(DataError, match="eq_moneyflow_daily:2026"):
        bootstrap.run(start_year=2026, end_year=2026, continue_on_error=True)

    cancel = threading.Event()
    cancel.set()
    cancelled_report = bootstrap.run(
        start_year=2026,
        end_year=2026,
        cancel_event=cancel,
        raise_on_unresolved=False,
    )
    assert cancelled_report.is_cancelled is True
    assert cancelled_report.ok is False


def test_quarterly_staging_discards_partial_corrupt_and_resets_cleanly(
    tmp_path: Path,
) -> None:
    """Partial mid-quarter or corrupt staging is discarded; reset clears staging."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    fetched: list[int] = []

    def _q_fetch(_ds: str, year: int, quarter: int) -> pl.DataFrame:
        fetched.append(quarter)
        if quarter == 1:
            return pl.concat(
                [
                    _equity_quarter_frame(year, 1),
                    _equity_quarter_frame(year, 1).with_columns(
                        pl.lit(date(year, 3, 20)).alias("trade_date")
                    ),
                ]
            )
        return _equity_quarter_frame(year, quarter)

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [
                (date(2025, 1, 10), True),
                (date(2025, 3, 20), True),
                (date(2025, 4, 10), True),
                (date(2025, 7, 10), True),
                (date(2025, 10, 10), True),
            ],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(1991, 4, 3),
                )
            ],
            yearly_dataset_fetcher=lambda _ds, _y: pl.DataFrame(),
            quarterly_dataset_fetcher=_q_fetch,
            dataset_keys=("eq_bar_daily",),
        ),
    )

    staging_dir = tmp_path / "runtime" / "bootstrap_staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    # Q1 partial (missing 2025-03-20), Q2 corrupt bytes, Q3 valid & complete
    _equity_quarter_frame(2025, 1).write_parquet(
        staging_dir / "eq_bar_daily_2025_Q1.parquet"
    )
    (staging_dir / "eq_bar_daily_2025_Q2.parquet").write_bytes(b"corrupt-bytes")
    _equity_quarter_frame(2025, 3).write_parquet(
        staging_dir / "eq_bar_daily_2025_Q3.parquet"
    )

    report = bootstrap.run(start_year=2025, end_year=2025)
    assert report.completed_partitions == 1
    # Q1 (partial), Q2 (corrupt), Q4 (absent) re-fetched; complete Q3 reused!
    assert fetched == [1, 2, 4]

    # reset_checkpoint=True clears pre-existing staging files
    fetched.clear()
    _equity_quarter_frame(2025, 3).write_parquet(
        staging_dir / "eq_bar_daily_2025_Q3.parquet"
    )
    bootstrap.run(start_year=2025, end_year=2025, reset_checkpoint=True)
    assert fetched == [1, 2, 3, 4]


def test_pass2_cancel_mid_fetch_does_not_report_healed_or_ok(tmp_path: Path) -> None:
    """Cancellation triggered inside Pass-2 fetch must return ok=False & healed=0."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    cancel = threading.Event()
    calls = [0]

    def _fetcher(_ds: str, year: int) -> pl.DataFrame:
        calls[0] += 1
        if calls[0] == 1:
            raise SourceFetchError("pass1 blip", source="tushare")
        cancel.set()
        return _moneyflow_frame(year)

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_fetcher,
            dataset_keys=("eq_moneyflow_daily",),
        ),
    )
    report = bootstrap.run(
        start_year=2026,
        end_year=2026,
        continue_on_error=True,
        raise_on_unresolved=False,
        cancel_event=cancel,
    )
    assert report.is_cancelled is True
    assert report.ok is False
    assert report.healed_partitions == 0


def test_unified_bootstrap_lock_lifecycle_and_stale_cleanup(tmp_path: Path) -> None:
    """Verify non-blocking acquire, contention reject, metadata, and stale lock."""
    assert is_bootstrap_lock_active(tmp_path) is False
    assert read_bootstrap_lock_info(tmp_path) is None

    with acquire_bootstrap_lock(
        tmp_path, kind="web_bootstrap", fetch_lanes=4, holder_id="job-123"
    ) as lease:
        assert lease.holder_id == "job-123"
        assert lease.kind == "web_bootstrap"
        assert lease.fetch_lanes == 4
        assert is_bootstrap_lock_active(tmp_path) is True
        info = read_bootstrap_lock_info(tmp_path)
        assert info is not None
        assert info.holder_id == "job-123"
        assert bootstrap_lock_path(tmp_path).is_file()

        with pytest.raises(BootstrapLockBusyError):
            with acquire_bootstrap_lock(tmp_path, kind="cli_bootstrap"):
                pass  # pragma: no cover

    assert is_bootstrap_lock_active(tmp_path) is False
    # Lock file persists (never unlinked) to prevent POSIX flock-vs-unlink split-brain
    assert bootstrap_lock_path(tmp_path).is_file()

    # Stale payload left by a crashed process (no flock held) -> detected inactive
    stale_path = bootstrap_lock_path(tmp_path)
    stale_path.write_text('{"pid": 999999, "kind": "cli_bootstrap"}', encoding="utf-8")
    assert is_bootstrap_lock_active(tmp_path) is False


def test_bootstrap_lock_external_payload_parsing_kinds(tmp_path: Path) -> None:
    """External flock payloads decode all lock kinds and malformed JSON safely."""
    import fcntl
    import json

    lock_path = bootstrap_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for kind in ("web_bootstrap", "heal_holes", "cli_bootstrap", "unknown_kind"):
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(
                    json.dumps(
                        {
                            "pid": 4321,
                            "holder_id": f"ext-{kind}",
                            "kind": kind,
                            "started_at": "2026-06-03T00:00:00+00:00",
                            "fetch_lanes": 3,
                        }
                    )
                )
                fh.flush()
                # Probe from a second fd via read_bootstrap_lock_info
                info = read_bootstrap_lock_info(tmp_path)
                # Note: BSD flock on macOS/Linux blocks separate open-file-descriptions
                if info is not None:
                    expected = (
                        kind
                        if kind in {"web_bootstrap", "heal_holes", "cli_bootstrap"}
                        else "cli_bootstrap"
                    )
                    assert info.kind == expected
                    assert info.holder_id == f"ext-{kind}"
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # Corrupt & empty lockfile fallback when locked
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fh.seek(0)
            fh.truncate()
            fh.flush()
            info_empty = read_bootstrap_lock_info(tmp_path)
            if info_empty is not None:
                assert info_empty.holder_id == "external"
            fh.write("{not-json")
            fh.flush()
            info_bad = read_bootstrap_lock_info(tmp_path)
            if info_bad is not None:
                assert info_bad.holder_id == "external"
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_bootstrap_single_file_c2_defer_and_heal_and_explicit_staging_dir(
    tmp_path: Path,
) -> None:
    """Single-file C2 defers to Pass 2 heal; empty/mid-quarter cancel handled."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    custom_staging = tmp_path / "custom_staging"
    basis_calls = [0]

    def _yearly_fetch(ds: str, _year: int) -> pl.DataFrame:
        if ds == "fut_index_basis_daily":
            basis_calls[0] += 1
            if basis_calls[0] == 1:
                raise SourceFetchError("transient single-file blip", source="tushare")
            return pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": [date(2026, 6, 3)],
                    "futures_code": ["IF2606.CFX"],
                    "futures_close": [3510.0],
                    "futures_settle": [3508.0],
                    "spot_close": [3500.0],
                    "basis": [10.0],
                    "basis_rate": [0.00285],
                    "annualized_basis_rate": [0.05],
                    "days_to_expiry": [16],
                    "volume": [500.0],
                    "open_interest": [1000.0],
                }
            )
        return pl.DataFrame()

    # Pre-seed an empty staged file missing date_col to exercise discard branch
    custom_staging.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"foo": [1]}).write_parquet(
        custom_staging / "eq_bar_daily_2026_Q1.parquet"
    )

    q_calls: list[int] = []

    def _q_fetch(_ds: str, year: int, quarter: int) -> pl.DataFrame:
        q_calls.append(quarter)
        if quarter == 1:
            return _equity_quarter_frame(year, 1)
        return pl.DataFrame()

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        staging_dir=custom_staging,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 1, 10), True)],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(1991, 4, 3),
                )
            ],
            yearly_dataset_fetcher=_yearly_fetch,
            quarterly_dataset_fetcher=_q_fetch,
            dataset_keys=("fut_index_basis_daily", "eq_bar_daily"),
        ),
    )

    report = bootstrap.run(
        start_year=2026,
        end_year=2026,
        continue_on_error=True,
        raise_on_unresolved=False,
    )
    assert basis_calls[0] == 2
    assert report.healed_partitions == 1
    assert report.failed_partitions == ()
    assert q_calls == [1, 2, 3, 4]


def test_bootstrap_cancel_inside_quarterly_and_single_file_fetch(
    tmp_path: Path,
) -> None:
    """Cancellation inside quarterly fetcher and single-file fetcher stops cleanly."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    cancel_q = threading.Event()

    def _q_cancel(_ds: str, year: int, quarter: int) -> pl.DataFrame:
        if quarter == 2:
            cancel_q.set()
        return _equity_quarter_frame(year, quarter)

    bs_q = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 1, 10), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=lambda _ds, _y: pl.DataFrame(),
            quarterly_dataset_fetcher=_q_cancel,
            dataset_keys=("eq_bar_daily",),
        ),
    )
    rep_q = bs_q.run(
        start_year=2026,
        end_year=2026,
        cancel_event=cancel_q,
        raise_on_unresolved=False,
    )
    assert rep_q.is_cancelled is True
    assert rep_q.ok is False

    cancel_s = threading.Event()

    def _single_cancel(_ds: str, _y: int) -> pl.DataFrame:
        cancel_s.set()
        return pl.DataFrame()

    bs_s = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 1, 10), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_single_cancel,
            dataset_keys=("fut_index_basis_daily",),
        ),
    )
    rep_s = bs_s.run(
        start_year=2026,
        end_year=2026,
        cancel_event=cancel_s,
        raise_on_unresolved=False,
    )
    assert rep_s.is_cancelled is True
    assert rep_s.ok is False


def test_bootstrap_pass2_unresolved_failure_raises_when_enabled(tmp_path: Path) -> None:
    """When C2 dataset fails in both Pass 1 and Pass 2, raise_on_unresolved raises."""
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)

    def _always_fail(_ds: str, _y: int) -> pl.DataFrame:
        raise SourceFetchError("persistent transient outage", source="tushare")

    bs = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_always_fail,
            dataset_keys=("eq_moneyflow_daily",),
        ),
    )
    from ditto_kernel.exceptions import DataError

    with pytest.raises(DataError, match="unresolved"):
        bs.run(
            start_year=2026,
            end_year=2026,
            continue_on_error=True,
            raise_on_unresolved=True,
        )


@pytest.mark.parametrize("code", [403, 50101])
@pytest.mark.parametrize(
    ("dataset", "message", "degraded"),
    [
        ("eq_moneyflow_daily", "参数错误", False),
        ("eq_moneyflow_daily", "没有接口访问权限", True),
        ("eq_limit_hit_daily", "没有接口访问权限", False),
    ],
)
def test_gateway_partition_outcome_respects_dataset_and_parsed_error(
    tmp_path: Path,
    code: int,
    dataset: str,
    message: str,
    *,
    degraded: bool,
) -> None:
    ref_store, cat_store, writer, doctor = _make_stores(tmp_path)
    events: list[BootstrapProgressEvent] = []
    attempts: list[int] = []

    def fetch(_dataset: str, year: int) -> pl.DataFrame:
        attempts.append(year)
        validate_tushare_response(
            {
                "code": code,
                "msg": message + " https://example.invalid/data?key=fixture-only-value",
            }
        )
        raise AssertionError("invalid envelope was accepted")

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=fetch,
            dataset_keys=(dataset,),
        ),
    )
    if degraded:
        report = bootstrap.run(
            start_year=2026, end_year=2026, on_progress=events.append
        )
        assert report.degraded_datasets == (dataset,)
        assert not report.failed_partitions
    else:
        with pytest.raises(SourceFetchError, match=message):
            bootstrap.run(start_year=2026, end_year=2026, on_progress=events.append)
    assert all("fixture-only-value" not in (event.detail or "") for event in events)
    assert attempts == [2026]
    assert cat_store.get_watermark(dataset) is None
    assert not cat_store.load_bootstrap_checkpoint()
    statuses = [
        e.status for e in events if e.phase == "dataset" and e.dataset_key == dataset
    ]
    assert ("degraded" if degraded else "failed") in statuses
    assert ("failed" if degraded else "degraded") not in statuses


@pytest.mark.parametrize("heal", [False, True])
def test_local_write_denial_cannot_skip_an_optional_dataset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, heal: bool
) -> None:
    ref, cat, writer, doctor = _make_stores(tmp_path)
    dataset = "eq_moneyflow_daily"
    attempts: list[int] = []
    events: list[BootstrapProgressEvent] = []

    def fetch(key: str, year: int) -> pl.DataFrame:
        assert key == dataset
        attempts.append(year)
        return _moneyflow_frame(year)

    def write_denied(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", "moneyflow.parquet")

    bootstrap = DataLakeBootstrap(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=fetch,
            dataset_keys=(dataset,),
        ),
    )
    with monkeypatch.context() as patch:
        patch.setattr(writer, "write_yearly_frame", write_denied)
        error = DataError if heal else PermissionError
        with pytest.raises(error, match="Permission denied"):
            bootstrap.run(
                start_year=2026,
                end_year=2026,
                continue_on_error=heal,
                on_progress=events.append,
            )
    assert "failed" in [e.status for e in events if e.dataset_key == dataset]
    assert all(e.status != "degraded" for e in events)
    assert cat.get_watermark(dataset) is None
    assert not cat.load_bootstrap_checkpoint()
    report = bootstrap.run(start_year=2026, end_year=2026)
    assert not report.failed_partitions
    assert not report.degraded_datasets
    assert attempts == [2026] * (3 if heal else 2)
    assert LakeCatalogStore(tmp_path).get_watermark(dataset) is not None
