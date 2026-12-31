"""Integration tests for Parquet lake, atomic swap, and hot cache."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Sequence
from datetime import date
from io import BufferedReader
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow, LakeCatalogStore
from ditto_data.ingestion.wave_scheduler import DataLakeWaveScheduler, WaveTaskPayload
from ditto_data.lake import _partition_integrity
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import (
    build_parquet_lineage_metadata,
    parse_parquet_lineage_metadata,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService, collect_query_partitions
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.unlock_review import UnlockHold, UnlockReview
from ditto_data.lake.writer import (
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.lake_alignment import LakeAlignmentContractError
from ditto_kernel.query_clock import QueryClock


@pytest.mark.integration
def test_lake_layout_covers_27_families_and_39_physical_paths() -> None:
    families = {spec.family for spec in LAKE_DATASET_SPECS.values()}
    assert len(LAKE_DATASET_SPECS) == 39
    assert len(families) == 27


@pytest.mark.integration
@pytest.mark.pit
def test_lake_writer_atomic_replace_and_concurrent_reads(tmp_path: Path) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    def _make_daily(close_value: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [2, 1],
                "trade_date": [date(2026, 6, 5), date(2026, 6, 4)],
                "open": [close_value, 10.0],
                "high": [close_value + 1.0, 10.5],
                "low": [close_value - 1.0, 9.8],
                "close": [close_value, 10.2],
                "pre_close": [close_value - 0.5, 10.0],
                "volume": [100_000.0, 200_000.0],
                "amount": [150_000_000.0, 2_040_000.0],
                "adj_factor": [1.0, 1.0],
                "up_limit": [close_value * 1.1, 11.0],
                "down_limit": [close_value * 0.9, 9.0],
                "limit_rule": ["NORMAL", "NORMAL"],
                "is_suspended": [False, False],
                "adj_status": ["OK", "OK"],
            }
        )

    receipt1 = writer.write_partition(
        "eq_bar_daily",
        _make_daily(1500.0),
        partition_key="2026",
        source="tushare",
    )
    assert receipt1.lake_generation_id == 1
    assert receipt1.path == lake_root / "eq" / "bar_daily" / "2026.parquet"
    assert receipt1.path.is_file()

    # Verify sorting invariant: (trade_date, instrument_id)
    stored = reader.read_partition("eq_bar_daily", "2026")
    assert stored["trade_date"].to_list() == [date(2026, 6, 4), date(2026, 6, 5)]
    assert stored["instrument_id"].to_list() == [1, 2]

    # Concurrent reader + writer stress over POSIX os.replace
    errors: list[Exception] = []
    stop_event = threading.Event()
    reads_completed = 0

    def _reader_loop() -> None:
        nonlocal reads_completed
        while not stop_event.is_set():
            try:
                frame = reader.read_partition("eq_bar_daily", "2026")
                assert frame.height == 2
                reads_completed += 1
            except Exception as exc:  # pragma: no cover - asserted empty
                errors.append(exc)
                return

    reader_thread = threading.Thread(target=_reader_loop)
    reader_thread.start()
    try:
        for step in range(1, 9):
            writer.write_partition(
                "eq_bar_daily",
                _make_daily(1500.0 + step),
                partition_key="2026",
                source="tushare",
            )
    finally:
        stop_event.set()
        reader_thread.join(timeout=10.0)

    assert not errors
    assert reads_completed > 0
    assert store.latest_generation_id("eq_bar_daily") == 9

    # L1 DQ pre-check: duplicate PK must reject write and keep generation unchanged.
    dup_df = pl.concat([_make_daily(1600.0), _make_daily(1600.0).head(1)])
    with pytest.raises(ValueError, match="duplicate primary key"):
        writer.write_partition("eq_bar_daily", dup_df, partition_key="2026")
    assert store.latest_generation_id("eq_bar_daily") == 9


def _row(day: date, close: float) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "pre_close": [close],
            "volume": [1000.0],
            "amount": [10000.0],
            "adj_factor": [1.0],
            "up_limit": [close * 1.1],
            "down_limit": [close * 0.9],
            "limit_rule": ["NORMAL"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )


@pytest.mark.integration
@pytest.mark.pit
def test_replaced_partition_cannot_certify_a_cached_result_for_another_price(
    tmp_path: Path,
) -> None:
    lake_root = tmp_path / "lake"
    state = tmp_path / "state"
    store = LakeCatalogStore(state)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    dataset = "eq_bar_daily"
    day = date(2026, 6, 5)
    writer.write_partition(dataset, _row(day, 10.0), partition_key="2026")
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=store),
        reference_store=ReferenceStore(state),
    )
    path = LAKE_DATASET_SPECS[dataset].partition_path(lake_root, "2026")
    original = path.read_bytes()

    def price() -> float:
        return float(
            query.query(
                dataset, clock=QueryClock.post_close(day), columns=["close"]
            ).item()
        )

    assert price() == 10.0
    # Simulate the same numbered catalog surviving a restored file. A warm
    # reader cannot present stale memory as the contents of the active file.
    _row(day, 22.0).write_parquet(path)
    assert price() == 22.0
    assert query.verified_partition_checksums({dataset: ["2026"]}) is None
    with collect_query_partitions():
        assert price() == 22.0
        path.write_bytes(original)
        assert query.observed_partition_checksums() is None
    with collect_query_partitions():
        assert price() == 10.0
        assert query.observed_partition_checksums() == {
            dataset: store.latest_partition_checksums(dataset)
        }
    assert query.observed_partition_checksums() is None


@pytest.mark.integration
def test_hot_cache_incrementally_reloads_only_changed_year_partition(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)

    read_log: list[tuple[str, str]] = []

    class _CountingReader(LakePartitionReader):
        def read_partition(
            self,
            dataset_key: str,
            partition_key: str = "all",
            *,
            columns: Sequence[str] | None = None,
        ) -> pl.DataFrame:
            read_log.append((dataset_key, partition_key))
            return super().read_partition(dataset_key, partition_key, columns=columns)

    counting_reader = _CountingReader(lake_root=lake_root)
    cache = LakeHotCache(reader=counting_reader, catalog_store=store)

    writer.write_partition(
        "eq_bar_daily", _row(date(2025, 12, 31), 10.0), partition_key="2025"
    )
    writer.write_partition(
        "eq_bar_daily", _row(date(2026, 6, 5), 11.0), partition_key="2026"
    )

    first = cache.get_dataset("eq_bar_daily")
    assert first.height == 2
    assert read_log == [("eq_bar_daily", "2025"), ("eq_bar_daily", "2026")]

    # Second read with same generation: 0 disk reads
    read_log.clear()
    second = cache.get_dataset("eq_bar_daily")
    assert second.height == 2
    assert read_log == []

    # Update only 2026: only 2026 is reloaded, 2025 stays hot in cache
    writer.write_partition(
        "eq_bar_daily", _row(date(2026, 6, 8), 12.0), partition_key="2026"
    )
    third = cache.get_dataset("eq_bar_daily")
    assert third.height == 2
    assert read_log == [("eq_bar_daily", "2026")]


@pytest.mark.integration
@pytest.mark.pit
def test_lake_writer_nullable_f_ann_date_yearly_and_idempotent_merge(
    tmp_path: Path,
) -> None:
    """Nullable f_ann_date coalesces to ann_date with zero drift on re-write."""
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    frame = pl.DataFrame(
        {
            "instrument_id": [1],
            "period_end_date": [date(2026, 3, 31)],
            "first_ann_date": pl.Series([None], dtype=pl.Date),
            "ann_date": [date(2026, 4, 15)],
            "available_date": [date(2026, 4, 15)],
            "statement_type": ["income"],
            "report_type": [1],
            "update_flag": [1],
            "total_revenue": [1e9],
            "net_profit_parent": [1e8],
            "total_assets": [1e10],
            "total_liabilities": [5e9],
            "parent_equity": [5e9],
            "operating_cash_flow": [2e8],
        }
    )

    receipts = writer.write_yearly_frame(
        "fin_statement_vintages",
        frame,
        merge_existing=True,
    )
    assert len(receipts) == 1
    assert receipts[0].partition_key == "2026"
    assert receipts[0].row_count == 1

    # Re-writing identical nullable-PK row must NOT duplicate or report false drift.
    second_receipts = writer.write_yearly_frame(
        "fin_statement_vintages",
        frame,
        merge_existing=True,
    )
    assert len(second_receipts) == 1
    assert second_receipts[0].row_count == 1
    assert second_receipts[0].rows_added == 0
    assert second_receipts[0].rows_removed == 0
    assert second_receipts[0].rows_modified == 0
    stored = reader.read_partition("fin_statement_vintages", "2026")
    assert stored.height == 1


@pytest.mark.integration
def test_hot_cache_concurrent_reloads_keep_consistent_generations(
    tmp_path: Path,
) -> None:
    """Concurrent readers + writers must never regress or corrupt cached generations."""
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=store)

    def _row(close: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 6, 5)],
                "open": [close],
                "high": [close],
                "low": [close],
                "close": [close],
                "pre_close": [close],
                "volume": [1000.0],
                "amount": [10000.0],
                "adj_factor": [1.0],
                "up_limit": [close * 1.1],
                "down_limit": [close * 0.9],
                "limit_rule": ["NORMAL"],
                "is_suspended": [False],
                "adj_status": ["OK"],
            }
        )

    writer.write_partition("eq_bar_daily", _row(10.0), partition_key="2026")

    errors: list[Exception] = []
    stop_event = threading.Event()

    def _reader_worker() -> None:
        last_close = 0.0
        while not stop_event.is_set():
            try:
                df = cache.get_dataset("eq_bar_daily")
                assert df.height == 1
                val = float(df["close"][0])
                assert val >= last_close
                last_close = val
            except Exception as exc:  # pragma: no cover - asserted empty
                errors.append(exc)
                return

    threads = [threading.Thread(target=_reader_worker) for _ in range(6)]
    for t in threads:
        t.start()
    try:
        for step in range(1, 9):
            writer.write_partition(
                "eq_bar_daily", _row(10.0 + step), partition_key="2026"
            )
    finally:
        stop_event.set()
        for t in threads:
            t.join(timeout=10.0)

    assert not errors
    final_df = cache.get_dataset("eq_bar_daily")
    assert float(final_df["close"][0]) == pytest.approx(18.0)

    # Reader & HotCache edge branches: missing partition, columns, years, invalidate
    assert reader.read_partition("eq_bar_daily", "2020", columns=["close"]).columns == [
        "close"
    ]
    assert reader.read_partition("eq_bar_daily", "2026", columns=["close"]).columns == [
        "close"
    ]
    assert reader.read_dataset(
        "macro_cn_indicator_vintages", columns=["value"]
    ).is_empty()
    assert reader.read_dataset(
        "eq_bar_daily", partition_keys=("2020",), columns=["close"]
    ).is_empty()
    assert reader.read_dataset("eq_bar_daily", columns=["close"]).height == 1

    assert cache.get_dataset("eq_bar_daily", years=(2026,)).height == 1
    assert cache.get_dataset("eq_bar_daily", years=(2020,)).is_empty()
    assert cache.cached_partition_count() >= 1
    cache.invalidate("eq_bar_daily")
    assert cache.cached_partition_count() == 0
    _ = cache.get_dataset("eq_bar_daily")
    cache.invalidate()
    assert cache.cached_partition_count() == 0

    # Schema inspection catches missing columns on a malformed Parquet file
    bad_path = lake_root / "macro" / "cn_indicator_vintages.parquet"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"only_one_col": [1]}).write_parquet(bad_path)
    insp = reader.inspect_lake_files()
    assert any("missing columns" in err for err in insp.schema_errors)


_UNLOCK = "corp_share_unlock_events"


def _unlock(quantity: float, instrument: int = 1) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [instrument],
            "unlock_date": [date(2026, 12, 18)],
            "ann_date": [date(2026, 12, 16)],
            "available_date": [date(2026, 12, 17)],
            "superseded_date": [date.max],
            "event_key": [f"holder-{instrument}"],
            "is_cancelled": [False],
            "share_type": ["首发"],
            "holder_name": ["甲"],
            "unlock_shares": [quantity],
            "unlock_share_ratio": [0.025],
        }
    )


def _other_unlock_partition(tmp_path: Path) -> LakeWriteReceipt:
    return LakePartitionWriter(
        lake_root=tmp_path / "other" / "lake",
        catalog_store=LakeCatalogStore(tmp_path / "other" / "state"),
    ).write_partition(_UNLOCK, _unlock(5000.0))


def _pending_review() -> UnlockReview:
    return UnlockReview(
        holds=(
            UnlockHold(
                instrument_id=1,
                unlock_date=date(2026, 12, 18),
                effective=QueryClock.pre_open(date(2026, 12, 17)),
                reason="quantity",
            ),
        )
    )


@pytest.mark.integration
def test_unlock_review_degrades_clean_refresh_until_explicit_clear(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    initial = writer.write_partition(
        _UNLOCK, _unlock(100), options=LakeWriteOptions(unlock_review=_pending_review())
    )
    held = store.get_watermark(_UNLOCK)
    assert held is not None
    assert held.status == "degraded"
    assert held.degraded_reason == "部分解禁股数或占比待核。"

    same = writer.write_dataset_frame(
        _UNLOCK,
        _unlock(100),
        options=LakeWriteOptions(merge_existing=True, run_id="same"),
    )
    assert same.lake_generation_id == initial.lake_generation_id
    assert store.get_watermark(_UNLOCK) == held
    changed = writer.write_dataset_frame(
        _UNLOCK,
        _unlock(120),
        options=LakeWriteOptions(merge_existing=True, run_id="changed"),
    )
    assert changed.lake_generation_id > same.lake_generation_id
    current = store.get_watermark(_UNLOCK)
    assert current is not None
    assert current.status == "degraded"
    assert current.degraded_reason == held.degraded_reason
    runs = {run.run_id: run for run in store.list_ingestion_runs(dataset_key=_UNLOCK)}
    assert runs["same"].rows_written == 0
    assert runs["changed"].rows_written == 1
    for run in runs.values():
        assert run.status == "degraded"
        assert run.error_message == held.degraded_reason

    cleared = writer.write_partition(
        _UNLOCK,
        _unlock(120),
        options=LakeWriteOptions(unlock_review=UnlockReview(holds=())),
    )
    assert cleared.lake_generation_id > changed.lake_generation_id
    ready = store.get_watermark(_UNLOCK)
    assert ready is not None
    assert ready.status == "ready"
    assert ready.degraded_reason is None


@pytest.mark.integration
@pytest.mark.parametrize("quantity", [100.0, 120.0], ids=["unchanged", "updated"])
def test_wave2_discloses_unlock_review_to_eod_despite_clean_batch(
    tmp_path: Path, quantity: float
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    initial = writer.write_partition(
        _UNLOCK, _unlock(100), options=LakeWriteOptions(unlock_review=_pending_review())
    )
    emitted: list[tuple[str, ...]] = []

    def fetch(_day: date) -> WaveTaskPayload:
        return WaveTaskPayload(frame=_unlock(quantity), partition_key="all")

    def emit(_day: date, *, degraded_datasets: tuple[str, ...]) -> None:
        emitted.append(degraded_datasets)

    scheduler = DataLakeWaveScheduler(
        reference_store=ReferenceStore(tmp_path / "state"),
        catalog_store=store,
        lake_writer=writer,
        task_handlers={_UNLOCK: fetch},
        on_eod_signal_ready=emit,
    )
    report = scheduler.run_wave(
        "wave2", target_date=date(2026, 12, 17), only_datasets=(_UNLOCK,)
    )
    (outcome,) = report.outcomes
    watermark = store.get_watermark(_UNLOCK)
    assert watermark is not None
    assert watermark.status == "degraded"
    assert outcome.generation_id == watermark.lake_generation_id
    if quantity == 100.0:
        assert outcome.generation_id == initial.lake_generation_id
    else:
        assert outcome.generation_id > initial.lake_generation_id
    assert outcome.status == "degraded"
    assert outcome.error_message == "部分解禁股数或占比待核。"
    assert report.degraded_signal_datasets == (_UNLOCK,)
    assert emitted == [(_UNLOCK,)]

    writer.write_partition(
        _UNLOCK,
        _unlock(quantity),
        options=LakeWriteOptions(unlock_review=UnlockReview(holds=())),
    )
    cleared = scheduler.run_wave(
        "wave2", target_date=date(2026, 12, 18), only_datasets=(_UNLOCK,)
    )
    (ready,) = cleared.outcomes
    assert ready.status == "success"
    assert ready.error_message is None
    assert cleared.degraded_signal_datasets == ()
    assert emitted == [(_UNLOCK,), ()]


@pytest.mark.integration
def test_unlock_review_keeps_only_current_source_issues_and_never_weakens_failure(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    rows = _unlock(100)
    writer.write_partition(
        _UNLOCK,
        rows,
        options=LakeWriteOptions(
            unlock_review=_pending_review(),
            status="degraded",
            degraded_reason="source_incomplete",
        ),
    )
    partial = store.get_watermark(_UNLOCK)
    assert partial is not None
    assert partial.status == "degraded"
    assert partial.degraded_reason == "source_incomplete; 部分解禁股数或占比待核。"

    writer.write_partition(_UNLOCK, rows, merge_existing=True)
    held = store.get_watermark(_UNLOCK)
    assert held is not None
    assert held.status == "degraded"
    assert held.degraded_reason == "部分解禁股数或占比待核。"

    writer.write_partition(
        _UNLOCK,
        rows,
        merge_existing=True,
        options=LakeWriteOptions(status="failed", degraded_reason="source_failed"),
    )
    failed = store.get_watermark(_UNLOCK)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.degraded_reason == "source_failed"


@pytest.mark.integration
@pytest.mark.pit
def test_unlock_late_revisions_close_all_rows_at_the_next_distinct_open(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)

    def disclosure(day: int, visible: int, quantity: float) -> pl.DataFrame:
        return _unlock(quantity).with_columns(
            pl.lit(date(2026, 12, day)).alias("ann_date"),
            pl.lit(date(2026, 12, visible)).alias("available_date"),
            pl.lit(None, dtype=pl.String).alias("share_type"),
        )

    first = pl.concat([disclosure(11, 14, 99), _unlock(100, 2), disclosure(12, 14, 75)])
    writer.write_partition(_UNLOCK, first)
    cancellation = disclosure(16, 17, 0).with_columns(
        pl.lit(True).alias("is_cancelled")
    )
    initial = writer.write_partition(_UNLOCK, cancellation, merge_existing=True)
    assert (initial.rows_added, initial.rows_modified) == (1, 2)
    late = disclosure(14, 15, 50)
    changed = writer.write_partition(_UNLOCK, late, merge_existing=True)
    assert (changed.rows_added, changed.rows_modified, changed.rows_removed) == (
        1,
        2,
        0,
    )
    rows = LakePartitionReader(root).read_partition(_UNLOCK, "all")
    assert rows.sort(["instrument_id", "ann_date"]).select(
        "unlock_shares", "superseded_date", "is_cancelled"
    ).rows() == [
        (99, date(2026, 12, 15), False),
        (75, date(2026, 12, 15), False),
        (50, date(2026, 12, 17), False),
        (0, date.max, True),
        (100, date.max, False),
    ]
    repeat = writer.write_partition(
        _UNLOCK, pl.concat([late, cancellation]).reverse(), merge_existing=True
    )
    assert repeat.lake_generation_id == changed.lake_generation_id


@pytest.mark.integration
def test_unlock_rebuild_rejects_a_split_duplicate_even_for_one_large_instrument(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    # A single security spans more than one row group. Its first and last
    # disclosures have the same nullable PK despite a different visible date.
    size = 131_073
    holders = pl.int_range(0, size, eager=True).cast(pl.String)
    rows = (
        pl.DataFrame({"holder_name": holders})
        .join(_unlock(10).drop("holder_name"), how="cross")
        .with_columns(
            pl.lit(None, dtype=pl.String).alias("share_type"),
            pl.col("holder_name").alias("event_key"),
        )
    )
    committed = writer.write_partition(_UNLOCK, rows)
    assert committed.row_count == size
    duplicate = rows.head(1).with_columns(
        pl.lit(date(2026, 12, 18)).alias("available_date")
    )
    for batch in (pl.concat([rows, duplicate]), pl.concat([duplicate, rows])):
        with pytest.raises(ValueError, match="1 duplicates"):
            writer.write_partition(_UNLOCK, batch)
    assert store.latest_generation_id() == committed.lake_generation_id
    assert store.latest_partition_checksums(_UNLOCK) == {
        "all": committed.checksum_sha256
    }


@pytest.mark.integration
def test_unlock_drift_counts_whole_instruments_at_unequal_partition_boundaries(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    # One instrument straddles a physical row group. A new leading instrument
    # changes the split point in the replacement; the old tail disappears.
    end = 131_072
    rows = (
        pl.DataFrame({"instrument_id": pl.int_range(2, end + 3, eager=True)})
        .join(_unlock(10).drop("instrument_id"), how="cross")
        .with_columns(pl.col("instrument_id").cast(pl.String).alias("event_key"))
    )
    split = rows.filter(pl.col("instrument_id") == end).with_columns(
        pl.lit(None, dtype=pl.String).alias("holder_name"),
        pl.lit("unidentified").alias("event_key"),
    )
    first = pl.concat([rows, split])
    writer.write_partition(_UNLOCK, first)
    earlier = _unlock(90).with_columns(pl.lit(date(2026, 12, 1)).alias("ann_date"))
    replacement = first.filter(pl.col("instrument_id") <= end + 1).with_columns(
        pl.when(pl.col("instrument_id") == end)
        .then(15)
        .otherwise(pl.col("unlock_shares"))
        .alias("unlock_shares")
    )
    result = writer.write_partition(
        _UNLOCK, pl.concat([earlier, replacement]).reverse()
    )
    assert (result.rows_added, result.rows_removed, result.rows_modified) == (1, 1, 2)
    drift = store.list_drift_logs(dataset_key=_UNLOCK, limit=1)[0]
    assert drift.business_date_min == drift.business_date_max == date(2026, 12, 16)
    assert len(set(drift.sample_keys)) == 2
    assert writer.write_partition(_UNLOCK, earlier).rows_removed == end + 1


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("instrument", [1, 2], ids=["same-size", "added"])
def test_unlock_replay_does_not_adopt_an_interrupted_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instrument: int
) -> None:
    state = tmp_path / "state"
    root = tmp_path / "lake"
    store = LakeCatalogStore(state)
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)
    first = writer.write_partition(_UNLOCK, _unlock(50.0))
    original = first.path.read_bytes()
    next_row = _unlock(5000.0, instrument)

    def interrupt(record: object) -> None:
        raise OSError("catalog commit interrupted")

    monkeypatch.setattr(store, "commit_lake_write", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        writer.write_partition(_UNLOCK, next_row, merge_existing=True)
    uncommitted = first.path.read_bytes()
    assert uncommitted != original

    reopened = LakeCatalogStore(state)
    retry = LakePartitionWriter(lake_root=root, catalog_store=reopened)
    for _ in range(2):
        with pytest.raises(LakeAlignmentContractError, match="解禁"):
            retry.write_partition(_UNLOCK, next_row, merge_existing=True)
    assert first.path.read_bytes() == uncommitted
    assert reopened.latest_generation_id() == first.lake_generation_id
    assert reopened.latest_partition_checksums(_UNLOCK) == {
        "all": first.checksum_sha256
    }

    first.path.write_bytes(original)
    updated = retry.write_partition(_UNLOCK, next_row, merge_existing=True)
    assert updated.lake_generation_id > first.lake_generation_id
    assert (updated.rows_added, updated.rows_modified) == (
        (0, 1) if instrument == 1 else (1, 0)
    )
    before = first.path.stat()
    replay = retry.write_partition(_UNLOCK, next_row, merge_existing=True)
    assert replay.lake_generation_id == updated.lake_generation_id
    assert replay.checksum_sha256 == updated.checksum_sha256
    assert first.path.stat().st_ino == before.st_ino
    assert first.path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.integration
@pytest.mark.pit
def test_unlock_same_generation_substitution_is_not_visible_to_queries_or_scans(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    root = tmp_path / "lake"
    store = LakeCatalogStore(state)
    first = LakePartitionWriter(lake_root=root, catalog_store=store).write_partition(
        _UNLOCK, _unlock(50.0)
    )
    reader = LakePartitionReader(root)
    cache = LakeHotCache(reader=reader, catalog_store=store)
    query = LakeQueryService(cache=cache, reference_store=ReferenceStore(state))
    clock = QueryClock.pre_open(date(2026, 12, 17))
    columns = ["unlock_shares"]
    assert query.query(_UNLOCK, clock=clock, columns=columns).item() == 50
    planned = cache.reader.scan_dataset(_UNLOCK, columns=columns)
    # The second file has a valid footer and the same row count and generation.
    alternate = _other_unlock_partition(tmp_path)
    assert alternate.lake_generation_id == first.lake_generation_id
    original = first.path.read_bytes()
    alternate.path.replace(first.path)
    assert planned.collect().item() == 50
    assert query.verified_partition_checksums({_UNLOCK: ["all"]}) is None
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        query.query(_UNLOCK, clock=clock, columns=columns)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        cache.reader.scan_dataset(_UNLOCK, columns=columns).collect()
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        cache.reader.read_dataset(_UNLOCK)

    restarted = LakeHotCache(
        reader=LakePartitionReader(root), catalog_store=LakeCatalogStore(state)
    )
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        restarted.get_dataset(_UNLOCK)
    first.path.write_bytes(original)
    assert query.query(_UNLOCK, clock=clock, columns=columns).item() == 50
    assert (
        restarted.reader.scan_dataset(_UNLOCK, columns=columns).collect().item() == 50
    )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("missing", ["catalog", "file"])
def test_unlock_half_missing_is_neither_empty_nor_a_merge_base(
    tmp_path: Path, missing: str
) -> None:
    root = tmp_path / "lake"
    store = LakeCatalogStore(tmp_path / "state")
    row = _unlock(50.0)
    first = LakePartitionWriter(lake_root=root, catalog_store=store).write_partition(
        _UNLOCK, row
    )
    if missing == "catalog":
        store = LakeCatalogStore(tmp_path / "new-state")
    else:
        first.path.rename(tmp_path / "original.parquet")
    cache = LakeHotCache(reader=LakePartitionReader(root), catalog_store=store)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        cache.get_dataset(_UNLOCK)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        cache.reader.read_dataset(_UNLOCK)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        cache.reader.scan_dataset(_UNLOCK).collect()
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        writer.write_partition(_UNLOCK, row, merge_existing=True)
    if missing == "file":
        with pytest.raises(LakeAlignmentContractError, match="解禁"):
            writer.write_partition(_UNLOCK, row)
    assert first.path.is_file() == (missing == "catalog")


@pytest.mark.integration
@pytest.mark.pit
def test_unlock_repeated_reads_hash_each_revision_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "lake"
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)
    row = _unlock(50.0)
    receipt = writer.write_partition(_UNLOCK, row)
    cache = LakeHotCache(reader=LakePartitionReader(root), catalog_store=store)
    original = receipt.path.read_bytes()
    reads: list[Path] = []
    digest = _partition_integrity.partition_sha256

    def counted(source: Path | BufferedReader) -> str:
        reads.append(source if isinstance(source, Path) else Path(source.name))
        return digest(source)

    monkeypatch.setattr(_partition_integrity, "partition_sha256", counted)
    for _ in range(2):
        assert cache.get_dataset(_UNLOCK).height == 1
        assert cache.reader.scan_dataset(_UNLOCK).collect().height == 1
        assert writer.write_partition(_UNLOCK, row).lake_generation_id == 1
    assert reads == [receipt.path]
    receipt.path.write_bytes(b"broken")
    for _ in range(2):
        with pytest.raises(LakeAlignmentContractError, match="解禁"):
            cache.get_dataset(_UNLOCK)
    assert len(reads) == 2
    receipt.path.write_bytes(original)
    assert cache.get_dataset(_UNLOCK).item(0, "unlock_shares") == 50
    assert len(reads) == 3


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("merge", [True, False])
def test_unlock_truncated_input_is_not_a_valid_base(
    tmp_path: Path, merge: bool
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    first = writer.write_partition(_UNLOCK, _unlock(50.0))
    first.path.write_bytes(b"broken")
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        writer.write_partition(_UNLOCK, _unlock(75.0), merge_existing=merge)
    assert store.latest_generation_id() == first.lake_generation_id
    assert first.path.read_bytes() == b"broken"


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    "restore_catalog", [False, True], ids=["file", "file-and-receipt"]
)
def test_unlock_restore_during_replay_cannot_issue_a_stale_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_catalog: bool
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    row = _unlock(50.0)
    first = writer.write_partition(_UNLOCK, row)
    substitute = _other_unlock_partition(tmp_path)
    watermark = store.get_watermark

    def swap_at_watermark(dataset_key: str) -> DatasetWatermarkRow | None:
        substitute.path.replace(first.path)
        if restore_catalog:
            restored = LakeCatalogStore(tmp_path / "other" / "state")
            monkeypatch.setattr(
                store,
                "latest_partition_generation",
                restored.latest_partition_generation,
            )
            return restored.get_watermark(dataset_key)
        return watermark(dataset_key)

    monkeypatch.setattr(store, "get_watermark", swap_at_watermark)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        writer.write_partition(_UNLOCK, row, merge_existing=True)
    assert store.latest_generation_id() == first.lake_generation_id
    assert (
        hashlib.sha256(first.path.read_bytes()).hexdigest()
        == substitute.checksum_sha256
    )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("old_units", [False, True], ids=["same-unit", "old-unit"])
def test_unlock_restore_between_verification_and_merge_does_not_relabel_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old_units: bool
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    first = writer.write_partition(_UNLOCK, _unlock(50.0))
    substitute = _other_unlock_partition(tmp_path).path
    if old_units:
        metadata = build_parquet_lineage_metadata(_UNLOCK)
        contracts = parse_parquet_lineage_metadata(metadata)
        contracts["unlock_shares"]["vendor_scale"] = 10_000
        metadata["ditto.field_contracts"] = json.dumps(contracts)
        _unlock(5000.0).write_parquet(substitute, metadata=metadata)
    restored = substitute.read_bytes()
    read = pl.read_parquet
    quantities: list[float] = []

    def restore_before_read(source: Path | BufferedReader) -> pl.DataFrame:
        substitute.replace(first.path)
        frame = read(source)
        quantities.append(frame.item(0, "unlock_shares"))
        return frame

    monkeypatch.setattr(pl, "read_parquet", restore_before_read)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        writer.write_partition(
            _UNLOCK, _unlock(75.0, instrument=2), merge_existing=True
        )
    assert quantities == [50.0]
    assert first.path.read_bytes() == restored
    assert store.latest_generation_id() == first.lake_generation_id
    assert store.latest_partition_checksums(_UNLOCK) == {"all": first.checksum_sha256}


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("initial", ["present", "absent", "identical"])
def test_unlock_restore_during_staging_cannot_be_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial: str
) -> None:
    store = LakeCatalogStore(tmp_path / "state")
    root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)
    path = LAKE_DATASET_SPECS[_UNLOCK].partition_path(root, "all")
    if initial != "absent":
        writer.write_partition(_UNLOCK, _unlock(50.0))
    generation = store.latest_generation_id()
    watermark = store.get_watermark(_UNLOCK)
    checksums = store.latest_partition_checksums(_UNLOCK)
    substitute = _other_unlock_partition(tmp_path).path
    if initial == "identical":
        substitute.write_bytes(path.read_bytes())
    restored = substitute.read_bytes()
    schema = pl.read_parquet_schema

    def restore_while_staged(staged: Path) -> dict[str, pl.DataType]:
        substitute.replace(path)
        return schema(staged)

    monkeypatch.setattr(pl, "read_parquet_schema", restore_while_staged)
    with pytest.raises(LakeAlignmentContractError, match="解禁"):
        writer.write_partition(
            _UNLOCK,
            _unlock(75.0, instrument=2),
            merge_existing=True,
            options=LakeWriteOptions(run_id="staged-merge"),
        )
    assert path.read_bytes() == restored
    assert not list(path.parent.glob("*.tmp"))
    assert store.latest_generation_id() == generation
    assert store.get_watermark(_UNLOCK) == watermark
    assert store.latest_partition_checksums(_UNLOCK) == checksums
    assert not store.list_ingestion_runs(dataset_key=_UNLOCK)
