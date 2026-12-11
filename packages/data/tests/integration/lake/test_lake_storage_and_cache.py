"""Integration tests for Parquet lake, atomic swap, hot cache, and ETF rules."""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.lake import (
    LAKE_DATASET_SPECS,
    LakeHotCache,
    LakePartitionReader,
    LakePartitionWriter,
    classify_etf_rules,
)
from ditto_data.state import StateControlStore


@pytest.mark.integration
def test_lake_layout_covers_18_families_and_26_physical_paths() -> None:
    families = {spec.family for spec in LAKE_DATASET_SPECS.values()}
    assert len(LAKE_DATASET_SPECS) == 26
    assert len(families) == 18


@pytest.mark.integration
def test_lake_writer_atomic_replace_and_concurrent_reads(tmp_path: Path) -> None:
    store = StateControlStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    def _make_daily(close_value: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [2, 1],
                "trade_date": [date(2026, 6, 5), date(2026, 6, 4)],
                "ts_code": ["600519.SH", "000001.SZ"],
                "board": ["MAIN", "MAIN"],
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
                "is_st": [False, False],
                "is_limit_up": [False, False],
                "is_limit_down": [False, False],
                "is_one_word_limit": [False, False],
                "adj_status": ["OK", "OK"],
                "source": ["tushare", "tushare"],
            }
        )

    receipt1 = writer.write_partition(
        "equity_daily",
        _make_daily(1500.0),
        partition_key="2026",
        source="tushare",
    )
    assert receipt1.lake_generation_id == 1
    assert receipt1.path == lake_root / "equity" / "daily" / "2026.parquet"
    assert receipt1.path.is_file()

    # Verify sorting invariant: (trade_date, instrument_id)
    stored = reader.read_partition("equity_daily", "2026")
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
                frame = reader.read_partition("equity_daily", "2026")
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
                "equity_daily",
                _make_daily(1500.0 + step),
                partition_key="2026",
                source="tushare",
            )
    finally:
        stop_event.set()
        reader_thread.join(timeout=10.0)

    assert not errors
    assert reads_completed > 0
    assert store.latest_generation_id("equity_daily") == 9

    # L1 DQ pre-check: duplicate PK must reject write and keep generation unchanged.
    dup_df = pl.concat([_make_daily(1600.0), _make_daily(1600.0).head(1)])
    with pytest.raises(ValueError, match="duplicate primary key"):
        writer.write_partition("equity_daily", dup_df, partition_key="2026")
    assert store.latest_generation_id("equity_daily") == 9


@pytest.mark.integration
def test_hot_cache_incrementally_reloads_only_changed_year_partition(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)

    read_log: list[tuple[str, str]] = []

    class _CountingReader(LakePartitionReader):
        def read_partition(self, dataset_key: str, partition_key: str) -> pl.DataFrame:
            read_log.append((dataset_key, partition_key))
            return super().read_partition(dataset_key, partition_key)

    counting_reader = _CountingReader(lake_root=lake_root)
    cache = LakeHotCache(reader=counting_reader, control_store=store)

    def _row(day: date, close: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [day],
                "ts_code": ["000001.SZ"],
                "board": ["MAIN"],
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
                "is_st": [False],
                "is_limit_up": [False],
                "is_limit_down": [False],
                "is_one_word_limit": [False],
                "adj_status": ["OK"],
                "source": ["tushare"],
            }
        )

    writer.write_partition(
        "equity_daily", _row(date(2025, 12, 31), 10.0), partition_key="2025"
    )
    writer.write_partition(
        "equity_daily", _row(date(2026, 6, 5), 11.0), partition_key="2026"
    )

    first = cache.get_dataset("equity_daily")
    assert first.height == 2
    assert read_log == [("equity_daily", "2025"), ("equity_daily", "2026")]

    # Second read with same generation: 0 disk reads
    read_log.clear()
    second = cache.get_dataset("equity_daily")
    assert second.height == 2
    assert read_log == []

    # Update only 2026: only 2026 is reloaded, 2025 stays hot in cache
    writer.write_partition(
        "equity_daily", _row(date(2026, 6, 8), 12.0), partition_key="2026"
    )
    third = cache.get_dataset("equity_daily")
    assert third.height == 2
    assert read_log == [("equity_daily", "2026")]


@pytest.mark.unit
def test_etf_rule_engine_classifies_all_categories_and_filters_lof() -> None:
    etf_basic = pl.DataFrame(
        {
            "ts_code": [
                "510300.SH",
                "159915.SZ",
                "588000.SH",
                "511010.SH",
                "518880.SH",
                "513100.SH",
                "511990.SH",
                "513050.SH",
                "510880.SH",
                "163406.SZ",
            ],
            "name": [
                "华泰柏瑞沪深300ETF",
                "易方达创业板ETF",
                "华夏科创50ETF",
                "国泰上证5年期国债ETF",
                "华安黄金ETF",
                "国泰纳斯达克100ETF(QDII)",
                "华宝添益货币ETF",
                "易方达中概互联港股ETF",
                "华泰柏瑞红利ETF",
                "兴全合润LOF",
            ],
            "fund_type": ["ETF"] * 9 + ["LOF"],
            "index_name": [
                "沪深300指数",
                "创业板指数",
                "上证科创板50成份指数",
                "上证5年期国债指数",
                "上海黄金交易所Au99.99",
                "纳斯达克100指数",
                "活期存款利率",
                "中证海外中国互联网50指数",
                "上证红利指数",
                "",
            ],
        }
    )

    classified = classify_etf_rules(etf_basic)
    by_code = {row["ts_code"]: row for row in classified.to_dicts()}

    # LOF filtered out
    assert "163406.SZ" not in by_code
    assert classified.height == 9

    # Broad A-share equity: T+1, 10%, nav_lag=0
    assert by_code["510300.SH"]["etf_category"] == "broad_equity"
    assert by_code["510300.SH"]["settlement_cycle"] == 1
    assert by_code["510300.SH"]["limit_pct"] == pytest.approx(0.10)
    assert by_code["510300.SH"]["nav_lag_days"] == 0

    # ChiNext & STAR: T+1, 20%
    assert by_code["159915.SZ"]["limit_pct"] == pytest.approx(0.20)
    assert by_code["588000.SH"]["limit_pct"] == pytest.approx(0.20)

    # Bond, gold, QDII, money market, HK: T+0
    assert by_code["511010.SH"]["etf_category"] == "bond"
    assert by_code["511010.SH"]["settlement_cycle"] == 0
    assert by_code["518880.SH"]["etf_category"] == "gold_commodity"
    assert by_code["518880.SH"]["settlement_cycle"] == 0
    assert by_code["513100.SH"]["etf_category"] == "cross_border_qdii"
    assert by_code["513100.SH"]["settlement_cycle"] == 0
    assert by_code["513100.SH"]["nav_lag_days"] == 2
    assert by_code["511990.SH"]["etf_category"] == "money_market"
    assert by_code["511990.SH"]["settlement_cycle"] == 0
    assert by_code["513050.SH"]["settlement_cycle"] == 0
    assert by_code["510880.SH"]["etf_category"] == "dividend"


@pytest.mark.unit
def test_etf_rules_preserves_nullable_column_schema_beyond_100_rows() -> None:
    """Sparse nullable columns like delist_date must not fail schema inference."""
    rows = 120
    frame = pl.DataFrame(
        {
            "ts_code": [f"51{i:04d}.SH" for i in range(rows)],
            "name": ["沪深300ETF"] * rows,
            "fund_type": ["ETF"] * rows,
            "delist_date": [None] * (rows - 1) + ["20260401"],
        }
    )
    classified = classify_etf_rules(frame)
    assert classified.height == rows
    assert classified["delist_date"][-1] == "20260401"
