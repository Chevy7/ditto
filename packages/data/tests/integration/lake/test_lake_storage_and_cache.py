"""Integration tests for Parquet lake, atomic swap, and hot cache."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService, collect_query_partitions
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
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
