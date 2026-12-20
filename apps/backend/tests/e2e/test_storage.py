"""数据存储验证测试.

验证 Tier 1 Lake v2 分区写入/读取与原子提交功能。
该测试属于 E2E 验证，使用 tmp_path 进行隔离测试。

参考文档：docs/plans/2026-02-17-e2e-validation-design.md 第 4 节
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_kernel.query_clock import QueryClock

from tests.e2e.parquet_helpers import (
    E2ELakeEnv,
    build_e2e_lake,
    seed_open_calendar,
    write_e2e_equity_bars,
)


@pytest.mark.e2e
@pytest.mark.integration
class TestStorage:
    """数据存储验证 - Lake v2 原子分区写入与查询.

    验证项清单:
    | 编号 | 验证项 | 验证方法 | 通过标准 |
    |------|--------|---------|---------|
    | S2-01 | Writer 写入完整性 | 写入 -> reader.read_dataset() | 写入数 = 读取行数 |
    | S2-02 | Reader 查询准确性 | 写入 -> LakeQueryService 条件查询 | 查询结果与预期一致 |
    | S2-03 | Upsert 幂等性 | 同一批数据 merge 写入 2 次 | 无重复记录 |
    | S2-04 | 范围查询正确性 | 跨年按日期范围查询 | 起止边界准确 |
    | S2-05 | 多标的顺序合并写入 | 逐标的 merge 写入 5 个标的 | 无数据污染 |
    | S2-06 | 原子替换失败回滚恢复 | 模拟原子提交失败 | 无脏数据残留且可恢复 |
    """

    def test_s2_01_writer_write_integrity(
        self,
        e2e_lake: E2ELakeEnv,
        sample_bars_df: pl.DataFrame,
    ) -> None:
        """S2-01: Writer 写入完整性验证."""
        expected_rows = sample_bars_df.height
        receipt = write_e2e_equity_bars(e2e_lake.writer, sample_bars_df, year=2024)

        assert receipt.rows_added == expected_rows, (
            f"写入行数不匹配: 期望 {expected_rows}, 实际 {receipt.rows_added}"
        )
        assert receipt.row_count == expected_rows

        actual_count = e2e_lake.reader.read_dataset("eq_bars_daily").height
        assert actual_count == expected_rows, (
            f"读取行数不匹配: 期望 {expected_rows}, 实际 {actual_count}"
        )

    def test_s2_02_reader_query_accuracy(
        self,
        e2e_lake: E2ELakeEnv,
        sample_bars_df: pl.DataFrame,
    ) -> None:
        """S2-02: Reader 查询准确性验证."""
        seed_open_calendar(
            e2e_lake.reference_store, date(2024, 1, 1), date(2024, 1, 15)
        )
        write_e2e_equity_bars(e2e_lake.writer, sample_bars_df, year=2024)
        clock = QueryClock.post_close(date(2024, 1, 10))

        df_by_id = e2e_lake.query.query(
            "eq_bars_daily", clock=clock, instrument_ids=[1000001]
        )
        assert df_by_id.height == 3, (
            f"按 instrument_id 查询结果不正确: 期望 3, 实际 {df_by_id.height}"
        )

        df_by_date = e2e_lake.query.query(
            "eq_bars_daily",
            clock=clock,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 3),
        )
        assert df_by_date.height == 2, (
            f"按日期范围查询结果不正确: 期望 2, 实际 {df_by_date.height}"
        )

        df_combined = e2e_lake.query.query(
            "eq_bars_daily",
            clock=clock,
            instrument_ids=[1000001],
            start_date=date(2024, 1, 3),
            end_date=date(2024, 1, 4),
        )
        assert df_combined.height == 2, (
            f"组合条件查询结果不正确: 期望 2, 实际 {df_combined.height}"
        )

        df_empty = e2e_lake.query.query(
            "eq_bars_daily", clock=clock, instrument_ids=[9999999]
        )
        assert df_empty.height == 0, (
            f"查询不存在的 ID 应返回空结果: 实际 {df_empty.height}"
        )

    def test_s2_03_upsert_idempotency(
        self,
        e2e_lake: E2ELakeEnv,
        sample_bars_df: pl.DataFrame,
    ) -> None:
        """S2-03: Upsert 幂等性验证."""
        expected_rows = sample_bars_df.height
        first_receipt = write_e2e_equity_bars(
            e2e_lake.writer, sample_bars_df, year=2024, merge_existing=True
        )
        assert first_receipt.rows_added == expected_rows, (
            f"第一次写入行数不匹配: 期望 {expected_rows}, 实际 {first_receipt.rows_added}"
        )

        second_receipt = write_e2e_equity_bars(
            e2e_lake.writer, sample_bars_df, year=2024, merge_existing=True
        )
        assert second_receipt.rows_added == 0, (
            f"重复写入应无新增: 实际新增 {second_receipt.rows_added}"
        )
        assert second_receipt.rows_modified == 0, (
            f"相同数据重复写入应无修改: 实际修改 {second_receipt.rows_modified}"
        )

        total_count = e2e_lake.reader.read_dataset("eq_bars_daily").height
        assert total_count == expected_rows, (
            f"总记录数应保持不变: 期望 {expected_rows}, 实际 {total_count}"
        )

    def test_s2_04_range_query_correctness(
        self,
        tmp_path: Path,
    ) -> None:
        """S2-04: 范围查询正确性验证（跨年分区边界）."""
        dates_2023 = [
            date(2023, 12, 25),
            date(2023, 12, 26),
            date(2023, 12, 27),
            date(2023, 12, 28),
            date(2023, 12, 29),
        ]
        dates_2024 = [
            date(2024, 1, 2),
            date(2024, 1, 3),
            date(2024, 1, 4),
            date(2024, 1, 5),
            date(2024, 1, 8),
        ]

        df_2023 = pl.DataFrame(
            {
                "instrument_id": [1000001] * 5,
                "trade_date": dates_2023,
                "open": [10.0] * 5,
                "high": [10.5] * 5,
                "low": [9.8] * 5,
                "close": [10.3] * 5,
                "volume": [1000000.0] * 5,
                "amount": [10000000.0] * 5,
            }
        )
        df_2024 = pl.DataFrame(
            {
                "instrument_id": [1000001] * 5,
                "trade_date": dates_2024,
                "open": [10.0] * 5,
                "high": [10.5] * 5,
                "low": [9.8] * 5,
                "close": [10.3] * 5,
                "volume": [1000000.0] * 5,
                "amount": [10000000.0] * 5,
            }
        )

        lake = build_e2e_lake(tmp_path / "range_lake")
        seed_open_calendar(lake.reference_store, date(2023, 12, 20), date(2024, 1, 15))
        write_e2e_equity_bars(lake.writer, df_2023, year=2023)
        write_e2e_equity_bars(lake.writer, df_2024, year=2024)

        df_range = lake.query.query(
            "eq_bars_daily",
            clock=QueryClock.post_close(date(2024, 1, 10)),
            start_date=date(2023, 12, 28),
            end_date=date(2024, 1, 4),
        )

        trade_dates = df_range["trade_date"].to_list()
        assert date(2023, 12, 28) in trade_dates, "起始日期 2023-12-28 应包含在结果中"
        assert date(2023, 12, 29) in trade_dates, "2023-12-29 应包含在结果中"
        assert date(2024, 1, 2) in trade_dates, "2024-01-02 应包含在结果中"
        assert date(2024, 1, 3) in trade_dates, "2024-01-03 应包含在结果中"
        assert date(2024, 1, 4) in trade_dates, "结束日期 2024-01-04 应包含在结果中"
        assert date(2023, 12, 27) not in trade_dates, "2023-12-27 不应包含在结果中"
        assert date(2024, 1, 5) not in trade_dates, "2024-01-05 不应包含在结果中"

    def test_s2_05_multi_ticker_concurrent_write(
        self,
        e2e_lake: E2ELakeEnv,
        multi_ticker_bars_df: pl.DataFrame,
    ) -> None:
        """S2-05: 多标的顺序合并写入验证."""
        tickers = multi_ticker_bars_df["instrument_id"].unique().to_list()
        records_per_ticker = 10

        for ticker in tickers:
            ticker_df = multi_ticker_bars_df.filter(pl.col("instrument_id") == ticker)
            write_e2e_equity_bars(
                e2e_lake.writer, ticker_df, year=2024, merge_existing=True
            )

        stored = e2e_lake.reader.read_dataset("eq_bars_daily")
        expected_total = len(tickers) * records_per_ticker
        assert stored.height == expected_total, (
            f"总记录数不正确: 期望 {expected_total}, 实际 {stored.height}"
        )

        for ticker in tickers:
            ticker_count = stored.filter(pl.col("instrument_id") == ticker).height
            assert ticker_count == records_per_ticker, (
                f"标的 {ticker} 记录数不正确: "
                f"期望 {records_per_ticker}, 实际 {ticker_count}"
            )

        all_ids = stored["instrument_id"].unique().to_list()
        assert set(all_ids) == set(tickers), f"instrument_id 列表不正确: {all_ids}"

    def test_s2_06_transaction_rollback_recovery(
        self,
        e2e_lake: E2ELakeEnv,
        sample_bars_df: pl.DataFrame,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """S2-06: 原子写入失败回滚与恢复验证."""
        valid_df = sample_bars_df.slice(0, 2)
        write_e2e_equity_bars(e2e_lake.writer, valid_df, year=2024)
        initial_count = e2e_lake.reader.read_dataset("eq_bars_daily").height

        def mock_replace_with_failure(*_args, **_kwargs):
            raise OSError("模拟磁盘写入失败")

        new_df = sample_bars_df.slice(2, 1)
        with monkeypatch.context() as patch:
            patch.setattr(
                "ditto_data.lake.writer.os.replace",
                mock_replace_with_failure,
            )
            with pytest.raises(OSError, match="模拟磁盘写入失败"):
                write_e2e_equity_bars(
                    e2e_lake.writer, new_df, year=2024, merge_existing=True
                )

        final_count = e2e_lake.reader.read_dataset("eq_bars_daily").height
        assert final_count == initial_count, (
            f"写入失败后数据不应改变: 期望 {initial_count}, 实际 {final_count}"
        )

        receipt = write_e2e_equity_bars(
            e2e_lake.writer, new_df, year=2024, merge_existing=True
        )
        assert receipt.rows_added == 1, (
            f"恢复后写入应成功: 实际新增 {receipt.rows_added}"
        )
        recovered_count = e2e_lake.reader.read_dataset("eq_bars_daily").height
        assert recovered_count == initial_count + 1, (
            f"恢复后数据应增加 1 条: 期望 {initial_count + 1}, 实际 {recovered_count}"
        )
